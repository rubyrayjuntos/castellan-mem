"""The release gate must not inherit authority over an operator's installation."""

import importlib.util
import io
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from zipfile import ZipFile

import pytest
from hypothesis import given
from hypothesis import strategies as st

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_gate.py"


def load_gate():
    assert SCRIPT.is_file(), "disposable release gate is not implemented"
    spec = importlib.util.spec_from_file_location("release_gate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_wheel(path, *, provider="hermes_librarian:register", scripts=True, core_requirement="castellan-mem==0.1.0"):
    path.mkdir(parents=True, exist_ok=True)
    wheel = path / "hermes_librarian-0.1.0-py3-none-any.whl"
    entries = ("[hermes_agent.memory_providers]\nhermes-librarian = " + provider
               + "\nhybrid-age = " + provider + "\n")
    if scripts:
        entries += "[console_scripts]\n"
        for prefix in ("hermes-librarian", "hermes-memory"):
            for name in ("install", "uninstall", "verify"):
                entries += f"{prefix}-{name} = hermes_librarian.{name}:main\n"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("hermes_librarian-0.1.0.dist-info/METADATA", f"Name: hermes-librarian\nVersion: 0.1.0\nRequires-Dist: {core_requirement}\n")
        archive.writestr("hermes_librarian-0.1.0.dist-info/entry_points.txt", entries)
        archive.writestr("hermes_librarian/__init__.py", "def register(ctx): pass\n")
        archive.writestr("hermes_memory/__init__.py", "")
        for name in (
            "hermes_librarian/_bundle/build_info.json", "hermes_librarian/_bundle/docker/Dockerfile",
            "hermes_librarian/_bundle/sql/migrations/V1__vector_age.sql",
            "hermes_librarian/_bundle/scripts/migrate.py",
            "hermes_librarian/_bundle/skills/hermes-librarian-setup/SKILL.md",
            "hermes_librarian/_bundle/modules/reference/manifest.yaml",
        ):
            archive.writestr(name, "")
    return wheel


def write_core_wheel(path, *, dependency="", extra="", version="0.1.0"):
    # Minimal zip fixtures exercise rejection paths; real wheels are exercised below.
    path.mkdir(parents=True, exist_ok=True)
    wheel = path / "castellan_mem-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        metadata = f"Name: castellan-mem\nVersion: {version}\n"
        if dependency:
            metadata += f"Requires-Dist: {dependency}\n"
        archive.writestr("castellan_mem-0.1.0.dist-info/METADATA", metadata)
        for name in ("__init__.py", "_bundle/build_info.json", "_bundle/sql/migrations/V1__vector_age.sql", "_bundle/modules/reference/manifest.yaml"):
            archive.writestr("castellan_mem/" + name, "")
        if extra:
            archive.writestr(extra, "")
    return wheel


def test_default_runs_disposable_checks_without_operator_credentials(tmp_path, monkeypatch):
    gate = load_gate()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='example'\n")
    (repo / ".env").write_text("DO_NOT_COPY=secret\n")
    (repo / "src").mkdir()
    (repo / "src" / ".env.production").write_text("DO_NOT_COPY=secret\n")
    (repo / "src" / "linked.py").symlink_to(repo / ".env")
    monkeypatch.setenv("HOME", str(tmp_path / "real-home"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "real-hermes"))
    monkeypatch.setenv("HYBRID_AGE_DSN", "postgres://operator:secret@localhost:5450/hermes_memory")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--migrate")
    calls = []
    homes = []

    def runner(argv, *, cwd, env):
        calls.append(argv)
        homes.append(Path(env["HOME"]))
        assert Path(env["HOME"]).is_dir()
        assert Path(env["HERMES_HOME"]).is_relative_to(env["HOME"])
        assert env["HOME"] != str(tmp_path / "real-home")
        if "provider-registration" in argv[-1]:
            # Only the construction smoke receives a non-listening placeholder, never the operator DSN.
            assert env["HYBRID_AGE_DSN"] == "postgresql://127.0.0.1:1/hermes_release_gate_smoke"
        else:
            assert "HYBRID_AGE_DSN" not in env
        assert "PYTEST_ADDOPTS" not in env
        assert env["PIP_NO_INDEX"] == "1"
        assert cwd != repo
        assert not (cwd / ".env").exists()
        assert not (cwd / "src" / ".env.production").exists()
        assert not (cwd / "src" / "linked.py").exists()
        if "wheel" in argv:
            destination = Path(argv[argv.index("--wheel-dir") + 1])
            if argv[-1] == ".":
                write_wheel(destination)
            else:
                write_core_wheel(destination)
        return subprocess.CompletedProcess(argv, 0, "do-not-print-secret", "")

    output = io.StringIO()
    assert gate.run_static(repo, runner=runner, output=output) == 0
    assert all(not home.exists() for home in homes)
    assert any("git" == cmd[0] and "init" in cmd for cmd in calls)
    assert any("git" == cmd[0] and "commit" in cmd for cmd in calls)
    assert any("pytest" in cmd for cmd in calls)
    assert any("ruff" in cmd and cmd[-3:] == ["src", "tests", "scripts/release_gate.py"] for cmd in calls)
    assert any("mypy" in cmd for cmd in calls)
    assert any("wheel" in cmd and "--no-build-isolation" in cmd for cmd in calls)
    assert any("provider-registration" in cmd[-1] for cmd in calls)
    assert not any(set(cmd) & {"docker", "dropdb", "hermes-memory-install", "hermes-memory-uninstall"} for cmd in calls)
    assert "do-not-print-secret" not in output.getvalue()
    assert "PASS" in output.getvalue()


def test_stage_source_keeps_files_the_unit_suite_reads(tmp_path):
    """Pytest in the static gate reads the explorer version, the legacy extractor, and the desktop plugin."""
    gate = load_gate()
    repo = tmp_path / "repo"
    (repo / "ui" / "graph-explorer").mkdir(parents=True)
    (repo / "ui" / "graph-explorer" / "package.json").write_text('{"version":"1.0.1"}\n')
    (repo / "ui" / "graph-explorer" / "node_modules").mkdir()
    (repo / "ui" / "graph-explorer" / "node_modules" / "left-pad.js").write_text("nope\n")
    (repo / "legacy" / "scripts").mkdir(parents=True)
    (repo / "legacy" / "scripts" / "graph_extractor.py").write_text("# extractor\n")
    plugin = repo / "desktop-plugins" / "graph-explorer"
    plugin.mkdir(parents=True)
    (plugin / "plugin.js").write_text("// page\n")
    (plugin / "README.md").write_text("# plugin\n")
    (plugin / "node_modules").mkdir()
    (plugin / "node_modules" / "left-pad.js").write_text("nope\n")
    (plugin / ".env").write_text("DO_NOT_COPY=secret\n")
    (repo / "RELEASE_CRITERIA.md").write_text("# criteria\n")
    (repo / "RELEASING.md").write_text("# releasing\n")
    (repo / "CONTRIBUTING.md").write_text("wip/*\n")
    (repo / "AGENTS.md").write_text("# agents\n")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "branch_cleanup.py").write_text("# cleanup\n")
    (repo / "packaging" / "core").mkdir(parents=True)
    (repo / "packaging" / "build_core.py").write_text("# standalone core stager\n")
    (repo / "packaging" / "core" / "pyproject.toml").write_text("[project]\n")
    (repo / "MANIFEST.in").write_text("include hermes_build_info.py\n")
    (repo / ".env").write_text("DO_NOT_COPY=secret\n")
    (repo / ".gitignore").write_text("docs/evals/longmemeval/500_run/artifacts/**\n")
    dest = tmp_path / "dest"
    gate._stage_source(repo, dest)
    assert (dest / "ui" / "graph-explorer" / "package.json").is_file()
    assert (dest / "legacy" / "scripts" / "graph_extractor.py").is_file()
    assert (dest / "desktop-plugins" / "graph-explorer" / "plugin.js").is_file()
    assert (dest / "desktop-plugins" / "graph-explorer" / "README.md").is_file()
    assert (dest / "RELEASE_CRITERIA.md").is_file()
    assert (dest / "RELEASING.md").is_file()
    assert (dest / "CONTRIBUTING.md").is_file()
    assert (dest / "AGENTS.md").is_file()
    assert (dest / "scripts" / "branch_cleanup.py").is_file()
    assert (dest / "packaging" / "build_core.py").is_file()
    assert (dest / "packaging" / "core" / "pyproject.toml").is_file()
    assert (dest / "MANIFEST.in").is_file()
    assert not (dest / "ui" / "graph-explorer" / "node_modules").exists()
    assert not (dest / "desktop-plugins" / "graph-explorer" / "node_modules").exists()
    assert not (dest / "desktop-plugins" / "graph-explorer" / ".env").exists()
    assert not (dest / ".env").exists()
    assert (dest / ".gitignore").is_file()
    assert "artifacts/**" in (dest / ".gitignore").read_text()


def test_static_stops_at_failed_command_and_suppresses_sensitive_output(tmp_path):
    gate = load_gate()
    (tmp_path / "pyproject.toml").write_text("")
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 17, "password=secret", "postgres://u:p@h/db")

    output = io.StringIO()
    assert gate.run_static(tmp_path, runner=runner, output=output) == 17
    assert len(calls) == 1
    assert "secret" not in output.getvalue()
    assert "postgres://" not in output.getvalue()
    assert "FAIL" in output.getvalue()


@pytest.mark.parametrize("dsn", [
    "", "postgres://u:p@localhost:5450/hermes_release_gate_x",
    "postgres://u:p@localhost:5452/hermes_release_gate_x",
    "postgres://u:p@localhost:5549/hermes_memory",
    "postgres://u:p@localhost:5549/hermes_memory_installed",
    "postgres://u:p@localhost:5549/hermes_test",
    "postgres://u:p@remote.example:5549/hermes_release_gate_x",
    "postgres://u:p@localhost/hermes_release_gate_x",
    "postgres://u:p@localhost:5549/hermes_release_gate_x?host=remote.example",
    "postgres://u:p@localhost:5549/hermes_release_gate_x#fragment",
    "postgres://u:p@localhost:5549/hermes_release_gate_",
    "postgres://u:p@localhost:5549/ordinary_database",
    "host=localhost port=5549 dbname=hermes_release_gate_x password=secret",
    "postgres://u:p@localhost:bad/hermes_release_gate_x",
    "postgres://u:p@localhost:0/hermes_release_gate_x",
])
def test_live_rejects_targets_that_are_not_explicitly_isolated(dsn):
    gate = load_gate()
    with pytest.raises(ValueError, match="isolated"):
        gate.validate_live_dsn(dsn)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_live_plan_is_guarded_redacted_and_never_executes(host, monkeypatch):
    gate = load_gate()
    dsn = f"postgresql://user:very-secret@{host}:5549/hermes_release_gate_case1"
    monkeypatch.setenv("HOME", "/operator/home")
    output = io.StringIO()
    assert gate.main(["--live", "--dsn", dsn], output=output) == 2
    text = output.getvalue()
    assert "very-secret" not in text
    assert dsn not in text
    assert "BLOCKED" in text
    assert "restart" in text and "recall" in text and "reinstall" in text
    assert "/operator/home" not in text
    assert "level-6" in text


def test_cli_rejects_live_without_dsn_and_dsn_without_live():
    gate = load_gate()
    for args in (["--live"], ["--dsn", "postgres://u:secret@localhost:5549/hermes_release_gate_x"]):
        output = io.StringIO()
        assert gate.main(args, output=output) == 2
        assert "secret" not in output.getvalue()


def test_wheel_validation_rejects_missing_or_wrong_discovery_contract(tmp_path):
    gate = load_gate()
    wheel = write_wheel(tmp_path, provider="wrong:entry")
    with pytest.raises(ValueError, match="provider"):
        gate.inspect_wheel(wheel)
    wheel = write_wheel(tmp_path, scripts=False)
    with pytest.raises(ValueError, match="console"):
        gate.inspect_wheel(wheel)
    wheel = write_wheel(tmp_path)
    gate.inspect_wheel(wheel)


def test_wheel_smoke_registers_without_real_configuration(monkeypatch):
    gate = load_gate()
    monkeypatch.delenv("HYBRID_AGE_DSN", raising=False)

    def build_and_smoke_only(argv, *, cwd, env):
        # Exercise the actual artifact in a fresh interpreter without recursively
        # running pytest. The rest of the command plan is covered above.
        if ("wheel" in argv or "provider-registration" in argv[-1]
                or "packaging/build_core.py" in argv or ("-c" in argv and argv[0] != "git") or "install" in argv):
            return gate.subprocess_runner(argv, cwd=cwd, env=env)
        return subprocess.CompletedProcess(argv, 0, "", "")

    output = io.StringIO()
    assert gate.run_static(SCRIPT.parents[1], runner=build_and_smoke_only, output=output) == 0, output.getvalue()


@pytest.mark.parametrize("kwargs", [
    {"extra": "hermes_librarian/__init__.py"},
    {"extra": "castellan/__init__.py"},
    {"dependency": "hermes-librarian>=1"},
    {"version": "9.0.0"},
])
def test_split_validation_rejects_bad_core(tmp_path, kwargs):
    gate = load_gate()
    adapter = write_wheel(tmp_path)
    core = write_core_wheel(tmp_path, **kwargs)
    with pytest.raises(ValueError):
        gate.inspect_split_wheels([adapter, core])


@pytest.mark.parametrize("requirement", ["castellan-mem>=0.1.0", "castellan-mem==0.2.0",
                                          "castellan-mem==0.1.0; python_version<'3.0'", "other==0.1.0"])
def test_split_validation_requires_unconditional_exact_core_pin(tmp_path, requirement):
    gate = load_gate()
    adapter = write_wheel(tmp_path, core_requirement=requirement)
    core = write_core_wheel(tmp_path)
    with pytest.raises(ValueError, match="exact core"):
        gate.inspect_split_wheels([adapter, core])


@pytest.mark.parametrize("raw,expected", [
    ("castellan-mem==1.9.0", ("castellan-mem", "==1.9.0", False)),
    ("castellan-mem == 1.9.0", ("castellan-mem", "==1.9.0", False)),
    ("castellan-mem (==1.9.0)", ("castellan-mem", "==1.9.0", False)),
    ("Castellan_Mem==1.9.0", ("castellan-mem", "==1.9.0", False)),
    ("psycopg[binary]>=3.0", ("psycopg", ">=3.0", False)),
    ("hermes-agent", ("hermes-agent", "", False)),
    ("foo; python_version < '3.12'", ("foo", "", True)),
    ("foo>=1.0,<2.0; os_name=='posix'", ("foo", ">=1.0,<2.0", True)),
    ("foo @ https://example.invalid/foo-1.0.tar.gz", ("foo", "", False)),
])
def test_requirement_parts_parse_wellformed(raw, expected):
    gate = load_gate()
    assert gate._requirement_parts(raw) == expected


@pytest.mark.parametrize("raw", ["", "==1.9.0", "foo;", "foo 1.0", "foo[bar==1.0", "-foo==1.0"])
def test_requirement_parts_reject_unparseable(raw):
    gate = load_gate()
    with pytest.raises(ValueError):
        gate._requirement_parts(raw)


_name_segment = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=6)
_version = st.lists(st.integers(0, 99), min_size=1, max_size=3).map(
    lambda parts: ".".join(map(str, parts)))


@given(segments=st.lists(_name_segment, min_size=1, max_size=3),
       separator=st.sampled_from(["-", "_", "."]),
       extras=st.one_of(st.none(), st.lists(_name_segment, min_size=1, max_size=2)),
       clauses=st.lists(st.tuples(
           st.sampled_from(["==", "!=", ">=", "<=", "~=", ">", "<"]), _version),
           min_size=0, max_size=2),
       marker=st.one_of(st.none(), st.sampled_from(
           ["python_version < '3.12'", "os_name == 'posix'"])),
       spaced=st.booleans())
def test_requirement_parts_round_trips_generated_requirements(
        segments, separator, extras, clauses, marker, spaced):
    gate = load_gate()
    name = separator.join(segments)
    raw = name
    if extras:
        raw += "[" + ",".join(extras) + "]"
    specifier = ",".join(op + version for op, version in clauses)
    if specifier:
        raw += (" " if spaced else "") + specifier
    if marker:
        raw += "; " + marker
    expected = (re.sub(r"[-_.]+", "-", name).lower(), specifier, marker is not None)
    assert gate._requirement_parts(raw) == expected


def test_split_inspection_runs_without_packaging(tmp_path):
    # The wheel CI job runs scripts/ci_wheel_install.py under the bare
    # setup-python interpreter, where `packaging` is not installed; the split
    # inspection it calls must not need it (PR #445, first CI run: the wheel
    # job died on ModuleNotFoundError: packaging).
    adapter = write_wheel(tmp_path)
    core = write_core_wheel(tmp_path)
    child = textwrap.dedent("""
        import importlib.abc
        import importlib.util
        import sys
        from pathlib import Path

        class NoPackaging(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "packaging" or fullname.startswith("packaging."):
                    raise ImportError("packaging is blocked in this interpreter")
                return None

        sys.meta_path.insert(0, NoPackaging())
        spec = importlib.util.spec_from_file_location("release_gate", sys.argv[1])
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        core, adapter = module.inspect_split_wheels([Path(p) for p in sys.argv[2:]])
        print(core.name, adapter.name)
    """)
    result = subprocess.run(
        [sys.executable, "-c", child, str(SCRIPT), str(adapter), str(core)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "castellan_mem" in result.stdout and "hermes_librarian" in result.stdout


@given(root=st.sampled_from(["hermes_librarian", "hermes_memory", "castellan", "hermes_agent"]),
       leaf=st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=30))
def test_split_validation_never_accepts_host_payload_in_core(root, leaf):
    gate = load_gate()
    with tempfile.TemporaryDirectory(prefix="split-ownership-") as directory:
        path = Path(directory)
        adapter = write_wheel(path)
        core = write_core_wheel(path, extra=f"{root}/{leaf}.py")
        with pytest.raises(ValueError, match="owned packages"):
            gate.inspect_split_wheels([core, adapter])


@pytest.mark.parametrize("entries,allowed", [
    ("[console_scripts]\ncastellan-mem = castellan_mem.db_cli:main\n", True),
    ("[hermes_agent.memory_providers]\nhybrid-age = castellan_mem:register\n", False),
    ("[console_scripts]\nhermes-memory-install = castellan_mem.db_cli:main\n", False),
    ("[console_scripts]\ncastellan-mem = hermes_librarian.install_cli:main\n", False),
    ("[console_scripts]\ncastellan-mem = castellan_mem.db_cli:main\nevil = arbitrary:run\n", False),
    ("[unknown_group]\ncastellan-mem = castellan_mem.db_cli:main\n", False),
])
def test_core_entry_points_only_allow_exact_owned_cli(tmp_path, entries, allowed):
    gate = load_gate()
    adapter = write_wheel(tmp_path)
    core = write_core_wheel(tmp_path)
    with ZipFile(core, "a") as archive:
        archive.writestr("castellan_mem-0.1.0.dist-info/entry_points.txt", entries)
    if allowed:
        assert gate.inspect_split_wheels([adapter, core]) == (core, adapter)
    else:
        with pytest.raises(ValueError, match="entry points"):
            gate.inspect_split_wheels([adapter, core])


def test_split_validation_requires_both_artifacts(tmp_path):
    gate = load_gate()
    adapter = write_wheel(tmp_path)
    with pytest.raises(ValueError, match="two"):
        gate.inspect_split_wheels([adapter])
    core = write_core_wheel(tmp_path)
    assert gate.inspect_split_wheels([adapter, core]) == (core, adapter)


def test_execute_requires_isolated_embed_url_and_refuses_operator_ollama():
    gate = load_gate()
    dsn = "postgresql://user:secret@127.0.0.1:5549/hermes_release_gate_case2"
    output = io.StringIO()
    assert gate.main(["--live", "--dsn", dsn, "--execute"], output=output) == 2
    assert "secret" not in output.getvalue()
    with pytest.raises(ValueError, match="isolated"):
        gate.validate_embed_url("http://127.0.0.1:11434/v1")
    with pytest.raises(ValueError, match="isolated"):
        gate.validate_embed_url("http://ollama.example:11436/v1")
    gate.validate_embed_url("http://127.0.0.1:11436/v1")


def test_live_run_stops_on_failed_snapshot_and_never_targets_operator_services(tmp_path, monkeypatch):
    gate = load_gate()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='example'\n")
    monkeypatch.setattr(gate.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None)
    calls = []

    def runner(argv, *, cwd, env):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "")

    dsn = "postgresql://hermes:secret@127.0.0.1:5461/hermes_release_gate_ab12"
    output = io.StringIO()
    assert gate.live_run(dsn, "http://127.0.0.1:11436/v1", repo=repo, runner=runner, output=output) == 1
    # Only the failed Git step and read-only Docker inspection (cleanup probes) may run.
    assert calls[0][0] == "git"
    assert all(call[:2] in (["docker", "container"], ["docker", "volume"]) and "inspect" in call for call in calls[1:])
    flat = " ".join(" ".join(argv) for argv in calls)
    for operator in ("5450", "5452", "11434", "hermes-memory-installed", "hermes_memory_installed", "/.hermes/plugins"):
        assert operator not in flat
    assert "secret" not in output.getvalue()


def test_live_run_refuses_without_hermes_cli(tmp_path, monkeypatch):
    gate = load_gate()
    monkeypatch.setattr(gate.shutil, "which", lambda name: None)
    dsn = "postgresql://hermes:secret@127.0.0.1:5461/hermes_release_gate_ab12"
    output = io.StringIO()
    assert gate.live_run(dsn, "http://127.0.0.1:11436/v1", repo=tmp_path, runner=None, output=output) == 1
    assert "hermes CLI not found" in output.getvalue()


def test_derived_compose_names_match_installer_contract():
    gate = load_gate()
    assert gate.derived_compose_names("postgresql://u:p@127.0.0.1:5461/hermes_release_gate_ab12") == (
        "hermes-release-gate-ab12", "hermes-release-gate-ab12-postgres", "hermes-release-gate-ab12_pgdata")



def test_static_failure_prints_pytest_failed_node_ids_but_not_secrets(tmp_path):
    gate = load_gate()
    (tmp_path / "pyproject.toml").write_text("")
    stdout = "\n".join([
        "E password=secret",
        "FAILED tests/test_a.py::test_one - AssertionError: postgres://u:p@h/db",
        "ERROR tests/test_b.py::test_two",
        "1 failed, 1 error, 3 passed in 0.10s",
    ])

    def runner(argv, **kwargs):
        code = 1 if "pytest" in argv else 0
        return subprocess.CompletedProcess(argv, code, stdout if code else "", "")

    output = io.StringIO()
    assert gate.run_static(tmp_path, runner=runner, output=output) == 1
    text = output.getvalue()
    assert "FAILED tests/test_a.py::test_one" in text
    assert "ERROR tests/test_b.py::test_two" in text
    assert "secret" not in text
    assert "postgres://" not in text
    assert "AssertionError" not in text
