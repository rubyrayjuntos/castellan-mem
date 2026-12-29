"""Companion-core handling in the install lifecycle harness.

Since the #382 split, the adapter pins castellan-mem by exact version and no
index can resolve it until the core is published, so the harness builds the
companion wheel from the spec's own tree and offers it to pip via
--find-links. Plan: docs/ops/install-lifecycle.md.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_install_lifecycle.py"
_spec = importlib.util.spec_from_file_location("ci_install_lifecycle", SCRIPT)
lifecycle = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = lifecycle
_spec.loader.exec_module(lifecycle)


@pytest.mark.parametrize("spec,expected", [
    ("git+file:///home/x/repo@abc123", (Path("/home/x/repo"), "abc123")),
    ("git+file:///home/x/repo@7ab89223a873d476f469414c828e320e1af3f033",
     (Path("/home/x/repo"), "7ab89223a873d476f469414c828e320e1af3f033")),
    ("git+https://github.com/rubyrayjuntos/castellan-mem@v1.6.0", None),
    ("hermes-agent==0.19.0", None),
    ("git+file:///home/x/repo", None),
    ("git+file://@abc123", None),
])
def test_parse_git_file_spec(spec, expected):
    assert lifecycle.parse_git_file_spec(spec) == expected


def _git_repo(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True)
    for rel, text in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "init", "-q", str(path)], check=True, env=env)
    subprocess.run(["git", "-C", str(path), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=ci", "-c",
                    "user.email=ci@example.invalid", "commit", "-qm", "fixture"],
                   check=True, env=env)
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def test_companion_core_none_for_index_spec(tmp_path):
    assert lifecycle.build_companion_core("hermes-librarian==1.9.0", tmp_path / "w") is None
    assert not (tmp_path / "w").exists()


def test_companion_core_none_when_tree_predates_split(tmp_path):
    repo = tmp_path / "repo"
    rev = _git_repo(repo, {"README.md": "monolith\n"})
    spec = f"git+file://{repo}@{rev}"
    assert lifecycle.build_companion_core(spec, tmp_path / "w") is None


# A stand-in for packaging/build_core.py with the same contract: stage a
# buildable castellan-mem project at --output.
_FIXTURE_BUILD_CORE = '''
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--output", type=Path, required=True)
out = parser.parse_args().output
(out / "src" / "castellan_mem").mkdir(parents=True)
(out / "pyproject.toml").write_text(
    "[build-system]\\n"
    "requires = [\\"setuptools>=68\\", \\"wheel\\"]\\n"
    "build-backend = \\"setuptools.build_meta\\"\\n"
    "[project]\\n"
    "name = \\"castellan-mem\\"\\n"
    "version = \\"1.9.0\\"\\n"
    "[tool.setuptools.packages.find]\\n"
    "where = [\\"src\\"]\\n"
    "include = [\\"castellan_mem\\"]\\n",
    encoding="utf-8")
(out / "src" / "castellan_mem" / "__init__.py").write_text("", encoding="utf-8")
'''


@pytest.mark.integration
def test_companion_core_builds_wheel_from_split_spec_tree(tmp_path):
    # pip wheel uses build isolation (downloads setuptools), like the real
    # harness run; that is why this test carries the integration marker.
    repo = tmp_path / "repo"
    rev = _git_repo(repo, {"packaging/build_core.py": _FIXTURE_BUILD_CORE})
    spec = f"git+file://{repo}@{rev}"
    links = lifecycle.build_companion_core(spec, tmp_path / "w")
    assert links is not None
    wheels = sorted(links.glob("castellan_mem-*.whl"))
    assert [w.name for w in wheels] == ["castellan_mem-1.9.0-py3-none-any.whl"]
