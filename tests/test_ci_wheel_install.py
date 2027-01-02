"""Clean-venv wheel smoke keeps a disposable home and a non-connecting DSN."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_wheel_install.py"


def load():
    spec = importlib.util.spec_from_file_location("ci_wheel_install", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wheel():
    return load()


def test_install_env_hides_the_repo_and_any_inherited_dsn(wheel, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "src"))
    monkeypatch.setenv("HYBRID_AGE_DSN", "postgres://hermes:secret@127.0.0.1:9/other")
    env = wheel.install_env(tmp_path)
    assert "PYTHONPATH" not in env
    assert env["HYBRID_AGE_DSN"] == wheel.SMOKE_DSN
    assert env["HYBRID_AGE_DSN"].endswith("/hermes_ci_wheel")
    assert ":1/" in env["HYBRID_AGE_DSN"]
    assert env["HOME"] == str(tmp_path / "home")
    assert env["HERMES_HOME"] == str(tmp_path / "home" / ".hermes")
    assert "secret" not in env["HYBRID_AGE_DSN"]


def test_build_info_refuses_unknown_and_dirty_ci_wheels(wheel):
    wheel.assess_build_info({"sha": "a" * 40, "dirty": True}, ci=False)
    wheel.assess_build_info({"sha": "a" * 40, "dirty": False}, ci=True)
    with pytest.raises(ValueError):
        wheel.assess_build_info({"sha": "unknown", "dirty": False}, ci=False)
    with pytest.raises(ValueError):
        wheel.assess_build_info({"sha": "a" * 40, "dirty": True}, ci=True)


def test_split_build_plan_installs_core_alone_then_adapter_and_retains_both(wheel, tmp_path, monkeypatch):
    # The fake runner covers command ordering and failure propagation without
    # downloading dependencies; test_release_gate exercises real built artifacts.
    from test_release_gate import write_core_wheel, write_wheel

    calls = []
    monkeypatch.setattr(wheel.tempfile, "mkdtemp", lambda **kw: str(tmp_path / "work"))
    (tmp_path / "work").mkdir()

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        if "--outdir" in argv:
            dest = Path(argv[argv.index("--outdir") + 1])
            if argv[-1].endswith("core-source"):
                write_core_wheel(dest)
            else:
                write_wheel(dest)

    adapter = wheel.build_and_install(tmp_path, runner=runner)
    assert adapter.name.startswith("hermes_librarian-")
    assert sorted(p.name.split("-0.")[0] for p in (tmp_path / "dist").glob("*.whl")) == ["castellan_mem", "hermes_librarian"]
    installs = [argv for argv, _ in calls if "pip" in argv and "install" in argv]
    assert len(installs) == 3
    assert installs[1][-1].endswith("castellan_mem-0.1.0-py3-none-any.whl")
    assert "--find-links" in installs[2]
    assert installs[2][-2].endswith("hermes_librarian-0.1.0-py3-none-any.whl")
    smokes = [(argv, kw) for argv, kw in calls if "-c" in argv]
    assert len(smokes) == 2
    assert "core-install" in smokes[0][0][0]
    assert "NoHermes" in smokes[0][0][-1]
    assert "provider registration failed" in smokes[1][0][-1]
    assert all("-I" in argv and "PYTHONPATH" not in kw["env"] for argv, kw in smokes)
    proofs = [(argv, kw) for argv, kw in calls if any("prove_castellan_clean_install.py" in arg for arg in argv)]
    assert len(proofs) == 1
    argv, kwargs = proofs[0]
    assert "core-install" in argv[0] and "-I" in argv
    assert kwargs["cwd"] == tmp_path / "work"
    assert "PYTHONPATH" not in kwargs["env"]
    assert kwargs["env"]["HOME"].endswith("proof-home")
    assert not (tmp_path / "work").exists()


@pytest.mark.parametrize("failure", ["smoke", "restart"])
def test_split_build_failure_does_not_publish_untested_wheels(wheel, tmp_path, monkeypatch, failure):
    from test_release_gate import write_core_wheel, write_wheel

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(wheel.tempfile, "mkdtemp", lambda **kw: str(work))

    def runner(argv, **kwargs):
        if "--outdir" in argv:
            dest = Path(argv[argv.index("--outdir") + 1])
            (write_core_wheel if argv[-1].endswith("core-source") else write_wheel)(dest)
        if (failure == "smoke" and "-c" in argv) or (
            failure == "restart" and any("prove_castellan_clean_install.py" in arg for arg in argv)
        ):
            raise RuntimeError(f"{failure} failed")

    with pytest.raises(RuntimeError, match=f"{failure} failed"):
        wheel.build_and_install(tmp_path, runner=runner)
    assert not (tmp_path / "dist").exists()
    assert not work.exists()


def test_workflows_name_the_free_checks_and_skip_operator_targets():
    root = Path(__file__).resolve().parents[1]
    ci = (root / ".github/workflows/ci.yml").read_text()
    health = (root / ".github/workflows/librarian-health.yml").read_text()
    schema = (root / "scripts/ci_schema_rehearsal.py").read_text()
    wheel_script = (root / "scripts/ci_wheel_install.py").read_text()
    for text in (ci, health, schema, wheel_script):
        assert "5450" not in text
        assert "5452" not in text
    assert "name: wheel (clean venv)" in ci
    assert "name: schema (fresh AGE)" in ci
    assert "name: release gate (static)" in ci
    assert "python scripts/ci_wheel_install.py" in ci
    assert "python scripts/ci_schema_rehearsal.py from-zero" in ci
    assert "--previous-tag v1.0.1" in ci
    assert "python scripts/release_gate.py\n" in ci
    assert "release_gate.py --live" not in ci
    assert "files: dist/*.whl" in ci
    assert "hermes-memory-wheel" in ci
    assert "github.event_name != 'schedule'" in ci
    assert "docker/Dockerfile" in health
    assert "pgvector/pgvector" not in health
    assert "hermes_ci_health" in health
    assert "hermes_pg_health" in health
