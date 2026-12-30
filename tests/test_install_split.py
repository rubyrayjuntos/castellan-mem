"""Split installer wiring. Fake wheel metadata isolates selection from dependency downloads."""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hermes_librarian import install_cli as cli


def wheel_at(root, version="1.9.0", name="castellan-mem"):
    path = root / "castellan_mem-1.9.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("castellan_mem-1.9.0.dist-info/METADATA",
                         f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    return path


def test_core_pin_is_read_from_export_not_checkout(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["castellan-mem==1.9.0"]\n')
    assert cli.core_version(tmp_path) == "1.9.0"
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = []\n')
    assert cli.core_version(tmp_path) is None


@pytest.mark.parametrize("dependency", ["castellan-mem>=1.9.0", "castellan-mem @ file:///core.whl"])
def test_nonexact_core_pin_refused(tmp_path, dependency):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ' + json.dumps([dependency]) + '\n')
    with pytest.raises(SystemExit, match="exact"):
        cli.core_version(tmp_path)


@pytest.mark.parametrize("name,version", [("other", "1.9.0"), ("castellan-mem", "1.8.0")])
def test_wrong_core_artifact_refused(tmp_path, name, version):
    with pytest.raises(SystemExit, match="--core-wheel"):
        cli.validate_core_wheel(wheel_at(tmp_path, version, name), "1.9.0")


def test_retained_local_core_wheel(tmp_path, monkeypatch):
    wheel = wheel_at(tmp_path)
    dist = SimpleNamespace(metadata={"Name": "castellan-mem"}, version="1.9.0",
                           read_text=lambda _: json.dumps({"url": wheel.as_uri()}))
    monkeypatch.setattr(cli.metadata, "distributions", lambda: [dist])
    assert cli.installed_core_wheel("1.9.0") == wheel
    wheel.unlink()
    with pytest.raises(SystemExit, match="--core-wheel"):
        cli.installed_core_wheel("1.9.0")


def test_network_core_is_not_reused(monkeypatch):
    dist = SimpleNamespace(metadata={"Name": "castellan-mem"}, version="1.9.0",
                           read_text=lambda _: '{"url":"https://example.test/core.whl"}')
    monkeypatch.setattr(cli.metadata, "distributions", lambda: [dist])
    with pytest.raises(SystemExit, match="local"):
        cli.installed_core_wheel("1.9.0")


def test_core_build_stages_outside_pin_and_preserves_metadata(tmp_path, monkeypatch):
    export = tmp_path / "pin"
    export.mkdir()
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[1:4] == ["-m", "pip", "wheel"]:
            wheel_at(export / ".install-wheels")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cli.subprocess, "run", run)
    wheel = cli.build_core_wheel(export, "1.9.0")
    assert wheel.is_file()
    assert commands[0][1] == str(export / "packaging" / "build_core.py")
    stage = Path(commands[0][-1])
    assert not stage.is_relative_to(export)
    assert not stage.parent.exists()
    assert "--no-deps" in commands[1]
    assert commands[1][-1] == str(stage)


def test_failed_core_build_stops_before_pip_install(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1, "", "build failed"))
    with pytest.raises(SystemExit, match="companion core build failed"):
        cli.build_core_wheel(tmp_path, "1.9.0")


@given(st.lists(st.sampled_from(["--require-virtualenv", "--disable-pip-version-check", "--upgrade"]), unique=True))
def test_all_pip_installs_receive_local_core_without_disabling_dependencies(flags):
    from unittest.mock import patch
    command = ["/dedicated/bin/python", "-m", "pip", "install", *flags, "/pin"]
    with patch.object(cli.subprocess, "run") as run:
        cli.companion_runner(Path("/core.whl"))(command, capture_output=True)
        assert run.call_args.args[0] == [*command, "/core.whl"]
        assert "--no-deps" not in run.call_args.args[0]
    assert command[-1] == "/pin"


def test_front_door_gets_companion_in_same_resolve(tmp_path, monkeypatch):
    from hermes_librarian import librarian_install
    export = tmp_path / "pin"
    export.mkdir()
    (export / "pyproject.toml").write_text("[project]\n")
    calls = []
    monkeypatch.setattr(librarian_install, "_print_manifest_resources", lambda: None)
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **_: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    assert librarian_install.install_plugin_skill_config(
        home=tmp_path / "home", distribution=export,
        runner=cli.companion_runner(Path("/core.whl"))) == 0
    assert calls[0][1:3] == ["-m", "venv"]
    assert calls[1][-2:] == [str(export), "/core.whl"]


def test_bundled_missing_core_refuses_before_home_write(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(cli, "HERMES_HOME", home)
    monkeypatch.setattr(cli, "is_checkout", lambda _: False)
    monkeypatch.setattr(cli, "resolve_bundle_pin", lambda _: ("v1.9.0", "a" * 40))
    monkeypatch.setattr(cli.metadata, "requires", lambda _: ["castellan-mem==1.9.0"])
    monkeypatch.setattr(cli.metadata, "distributions", lambda: [])
    with pytest.raises(SystemExit, match="--core-wheel"):
        cli.main(["--yes"])
    assert not home.exists()


@pytest.mark.parametrize("bundled", [False, True])
def test_main_supplies_core_to_cli_and_dedicated_venv(tmp_path, monkeypatch, bundled):
    from hermes_librarian import librarian_install, preinstall
    home = tmp_path / "home"
    wheel = wheel_at(tmp_path)
    monkeypatch.setattr(cli, "HERMES_HOME", home)
    monkeypatch.setattr(cli, "PLUGIN_DIRS", (home / "plugins" / "hermes-librarian",))
    monkeypatch.setattr(cli, "CONFIG_PATHS", (home / "config.yaml",))
    monkeypatch.setattr(cli, "is_checkout", lambda _: not bundled)
    monkeypatch.setattr(cli, "resolve_bundle_pin", lambda _: ("v1.9.0", "a" * 40))
    monkeypatch.setattr(cli, "resolve_pin", lambda *_: ("HEAD", "a" * 40))
    monkeypatch.setattr(cli, "require_git_checkout", lambda _: None)
    monkeypatch.setattr(cli, "ensure_local_embed_model", lambda _: None)
    monkeypatch.setattr(cli, "restart_hermes_gateway", lambda _: None)
    monkeypatch.setattr(preinstall, "image_present", lambda *_: False)
    monkeypatch.setattr(librarian_install, "_print_manifest_resources", lambda: None)
    monkeypatch.setattr(librarian_install, "_installed_spec", lambda: "/retained/adapter.whl")
    monkeypatch.setattr(cli.metadata, "requires", lambda _: ["castellan-mem==1.9.0"])
    monkeypatch.setattr(cli, "installed_core_wheel", lambda _: wheel)
    monkeypatch.setitem(sys.modules, "hermes_librarian.graph_api", SimpleNamespace(
        start_daemon=lambda: None, wait_ready=lambda **_: True))

    def export_pin(repo, sha, dest):
        package = dest / "src" / "hermes_librarian"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (dest / "pyproject.toml").write_text('[project]\ndependencies = ["castellan-mem==1.9.0"]\n')

    builds = []
    monkeypatch.setattr(cli, "export_pin", export_pin)
    monkeypatch.setattr(cli, "export_bundle", lambda *_: None)
    monkeypatch.setattr(cli, "build_core_wheel", lambda export, version: builds.append((export, version)) or wheel)
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda command, **_: calls.append(command) or subprocess.CompletedProcess(command, 0, "", ""))
    args = ["--yes", "--dsn", "postgres://hermes:test@127.0.0.1:5450/hermes_memory", "--reuse-dsn"]
    if not bundled:
        args += ["--ref", "HEAD"]
    assert cli.main(args) == 0
    installs = [cmd for cmd in calls if cmd[1:4] == ["-m", "pip", "install"]]
    assert len(installs) == (1 if bundled else 2)
    assert all(cmd[-1] == str(wheel) and "--no-deps" not in cmd for cmd in installs)
    assert installs[-1][0] == str(home / "hermes-librarian" / "venv" / "bin" / "python")
    assert len(builds) == (0 if bundled else 1)
    if builds:
        assert builds[0][1] == "1.9.0"
        assert not builds[0][0].exists()  # export cleaned after both installs
