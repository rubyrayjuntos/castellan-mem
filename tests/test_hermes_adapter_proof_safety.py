"""Safety invariants for the disposable real-package acceptance proof.

These synthetic path/environment tests exercise guards only; they do not stand
in for the proof's mandatory real host/wheel/database/embedding acceptance.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

SPEC = importlib.util.spec_from_file_location(
    "adapter_proof", Path(__file__).resolve().parents[1] / "scripts/prove_hermes_adapter.py")
assert SPEC and SPEC.loader
proof = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proof)


@given(st.integers(min_value=-100000, max_value=100000))
def test_port_guard_accepts_only_nonreserved_unprivileged_ports(port):
    allowed = 1024 <= port <= 65535 and port not in {5450, 5452, 5461}
    if allowed:
        assert proof.validate_port(port) == port
    else:
        with pytest.raises(ValueError):
            proof.validate_port(port)


@pytest.mark.parametrize("port", [True, False, None, "5474", 5474.0])
def test_port_guard_rejects_noninteger_ports(port):
    with pytest.raises(ValueError):
        proof.validate_port(port)


@pytest.mark.parametrize("port", [5450, 5452, 5461])
def test_live_database_ports_are_always_refused(port):
    with pytest.raises(ValueError):
        proof.validate_port(port)


def test_environment_does_not_inherit_credentials_or_live_paths(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "CASTELLAN_PG_PASSWORD", "PGPASSWORD", "HYBRID_AGE_DSN",
                 "HERMES_HOME", "HERMES_PROFILE", "PYTHONPATH", "PYTHONHOME", "DOCKER_HOST"):
        monkeypatch.setenv(name, "private-live-value")
    env = proof.clean_env(tmp_path)
    assert "private-live-value" not in env.values()
    assert Path(env["HERMES_HOME"]).is_relative_to(tmp_path)
    assert Path(env["HOME"]).is_relative_to(tmp_path)
    assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"


def test_owned_path_guard_refuses_root_sibling_and_symlink_escape(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    assert proof.assert_owned(work / "new" / "file", work) == work / "new" / "file"
    outside = tmp_path / "outside"
    outside.mkdir()
    (work / "escape").symlink_to(outside, target_is_directory=True)
    for path in (work, tmp_path, outside / "file", work / "escape" / "file"):
        with pytest.raises(ValueError):
            proof.assert_owned(path, work)


def test_profile_hash_never_reads_secrets_or_follows_symlinks(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    profile = home / "profiles" / "other"
    plugin = profile / "plugins" / "example"
    plugin.mkdir(parents=True)
    (profile / "config.yaml").write_text("memory: {provider: builtin}")
    (profile / ".env").write_text("SYNTHETIC_SECRET=do-not-read")
    (profile / "auth.json").write_text("do-not-read")
    (plugin / "credentials.json").write_text("do-not-read")
    (plugin / "__init__.py").write_text("# public plugin source")
    outside = tmp_path / "secret.py"
    outside.write_text("do-not-read")
    (plugin / "linked.py").symlink_to(outside)
    original = Path.read_bytes
    forbidden = {profile / ".env", profile / "auth.json", plugin / "credentials.json", outside}

    def checked(path):
        assert path not in forbidden
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", checked)
    first = proof.profile_fingerprint(home)
    assert first["files"] == 3
    assert proof.profile_fingerprint(home) == first
    (plugin / "__init__.py").write_text("# changed source")
    assert proof.profile_fingerprint(home)["sha256"] != first["sha256"]


def test_missing_model_fails_without_network_or_synthetic_fallback(tmp_path):
    with pytest.raises(ValueError, match="refusing download or fake embeddings"):
        proof.copy_model(tmp_path / "absent", tmp_path)


def test_runner_redacts_generated_password_and_records_real_exit(tmp_path):
    import sys
    runner = proof.Runner(tmp_path, proof.clean_env(tmp_path))
    runner.redact.append("synthetic-disposable-password")
    with pytest.raises(RuntimeError, match="exit 7"):
        runner.run("failure", [sys.executable, "-I", "-c",
                   "print('synthetic-disposable-password'); raise SystemExit(7)"])
    text = (tmp_path / "01-failure.log").read_text()
    assert "synthetic-disposable-password" not in text
    assert "<disposable-secret-redacted>" in text
