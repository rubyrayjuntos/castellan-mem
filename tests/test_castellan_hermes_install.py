"""Offline install/config and package-boundary checks; no host or DB needed."""
from __future__ import annotations

import ast
import json
import tomllib
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from castellan_hermes.config import load, validate
from castellan_hermes.install import install, uninstall


def test_install_upgrade_uninstall_restores_only_provider(tmp_path):
    (tmp_path / "config.yaml").write_text("memory:\n  provider: builtin\n  custom: keep\nother: keep\n")
    install(tmp_path)
    install(tmp_path)
    config = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert config["memory"] == {"provider": "castellan", "custom": "keep"}
    config["new_owner_key"] = "retain"
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    uninstall(tmp_path)
    uninstall(tmp_path)
    config = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert config["memory"]["provider"] == "builtin"
    assert config["other"] == "keep" and config["new_owner_key"] == "retain"
    assert not (tmp_path / "plugins/castellan").exists()


def test_uninstall_preserves_new_provider_selection(tmp_path):
    install(tmp_path)
    (tmp_path / "config.yaml").write_text("memory:\n  provider: owner-choice\n")
    uninstall(tmp_path)
    assert yaml.safe_load((tmp_path / "config.yaml").read_text())["memory"]["provider"] == "owner-choice"


def test_install_refuses_unmanaged_or_changed_shim(tmp_path):
    path = tmp_path / "plugins/castellan"
    path.mkdir(parents=True)
    (path / "__init__.py").write_text("# owner plugin")
    with pytest.raises(ValueError, match="unmanaged"):
        install(tmp_path)
    (path / "__init__.py").unlink()
    path.rmdir()
    install(tmp_path)
    (path / "__init__.py").write_text("# changed")
    with pytest.raises(ValueError, match="changed"):
        uninstall(tmp_path)
    assert (path / "__init__.py").read_text() == "# changed"


def test_install_refuses_symlink_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "plugins").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        install(profile)
    assert not list(outside.iterdir())


@pytest.mark.parametrize("port", [5450, 5452, 5461])
def test_config_forbids_reserved_ports(port):
    with pytest.raises(ValueError):
        validate({"core": {"port": port}})


def test_legacy_tiered_injection_default_and_remove_default(tmp_path):
    settings, _ = load(tmp_path, "caller")
    assert settings.owner == "caller" and settings.remove_memory
    (tmp_path / "config.yaml").write_text("hybrid_age:\n  tiered_injection: false\n")
    assert not load(tmp_path)[0].tiered_injection_enabled
    (tmp_path / "castellan.yaml").write_text(json.dumps({"remove_memory": False}))
    assert not load(tmp_path)[0].remove_memory


@given(st.text(min_size=1).filter(lambda s: s not in {"owner", "scope", "core", "remove_memory", "tiered_injection_enabled"}))
def test_unknown_config_fields_never_silently_accepted(key):
    with pytest.raises(ValueError):
        validate({key: True})


def test_own_distribution_is_public_api_only_and_legacy_unchanged():
    root = Path(__file__).parents[1]
    metadata = tomllib.loads((root / "packaging/hermes/pyproject.toml").read_text())
    assert metadata["project"]["name"] == "castellan-hermes"
    assert "castellan-mem==1.9.0" in metadata["project"]["dependencies"]
    assert metadata["tool"]["setuptools"]["packages"]["find"]["include"] == ["castellan_hermes", "castellan_hermes.*"]
    for path in (root / "src/castellan_hermes").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [x.name for x in node.names] if isinstance(node, ast.Import) else []
            assert not any(n.startswith(("castellan_mem.", "hermes_librarian", "psycopg", "asyncpg")) for n in names)
