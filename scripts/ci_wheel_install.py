#!/usr/bin/env python3
"""Build disjoint core/adapter wheels and smoke them in fresh venvs.

The standalone core is staged outside the checkout. A core-only venv proves
host-independent imports; a separate adapter venv installs both local wheels
and checks provider registration. Neither smoke opens a database connection.
Both tested artifacts are copied to dist only after all checks pass. The core
venv also runs the disposable PostgreSQL save/restart/recall regression.

Prints ``wheel_install_seconds=`` from this process's own clock.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

try:
    from release_gate import CORE_SMOKE, inspect_split_wheels
except ModuleNotFoundError:
    from scripts.release_gate import CORE_SMOKE, inspect_split_wheels

ROOT = Path(__file__).resolve().parents[1]
SMOKE_DSN = "postgresql://127.0.0.1:1/hermes_ci_wheel"

SMOKE = r"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import castellan_mem
import hermes_librarian

installed = Path(hermes_librarian.__file__).resolve()
if "site-packages" not in installed.parts:
    raise SystemExit("import is not the installed wheel: " + str(installed))
core_installed = Path(castellan_mem.__file__).resolve()
if "site-packages" not in core_installed.parts:
    raise SystemExit("core import is not from the installed wheel: " + str(core_installed))
if importlib.util.find_spec("castellan") is not None:
    raise SystemExit("legacy castellan package is present in the installed wheel")
try:
    __import__("castellan")
except ModuleNotFoundError:
    pass
else:
    raise SystemExit("legacy castellan import unexpectedly succeeded")

providers = []

class Context:
    def register_memory_provider(self, provider):
        providers.append(provider)

hermes_librarian.register(Context())
if len(providers) != 1 or type(providers[0]).__name__ != "HermesLibrarianMemoryProvider":
    raise SystemExit("provider registration failed")

import importlib.metadata as md

entry_points = {ep.name: ep.value for ep in md.entry_points(group="hermes_agent.memory_providers")}
if (entry_points.get("hermes-librarian") != "hermes_librarian:register"
        or entry_points.get("hybrid-age") != "hermes_librarian:register"):
    raise SystemExit("provider entry point mismatch")
scripts = {ep.name for ep in md.entry_points(group="console_scripts")}
needed = {f"{prefix}-{name}" for prefix in ("hermes-librarian", "hermes-memory")
          for name in ("install", "uninstall", "verify", "migrate")}
missing = needed - scripts
if missing:
    raise SystemExit("missing console scripts: " + ",".join(sorted(missing)))

info_path = installed.parent / "_bundle" / "build_info.json"
info = json.loads(info_path.read_text(encoding="utf-8"))
sha = str(info.get("sha", ""))
if sha in ("", "unknown"):
    raise SystemExit("wheel has no commit id")
if os.environ.get("CI") == "true" and info.get("dirty"):
    raise SystemExit("refusing a dirty wheel on CI")
print("PASS wheel install", hermes_librarian.__version__, "sha=" + sha[:12], "dirty=" + str(bool(info.get("dirty"))))
"""


def install_env(work: Path) -> dict[str, str]:
    """Smoke environment: disposable home, no inherited Python path, no connection."""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    home = work / "home"
    hermes_home = home / ".hermes"
    hermes_home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env["HERMES_HOME"] = str(hermes_home)
    env["HYBRID_AGE_DSN"] = SMOKE_DSN
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def assess_build_info(info: dict, *, ci: bool) -> None:
    """Fail closed on a wheel that cannot be pinned. Dirty fails only on CI."""
    sha = str(info.get("sha", ""))
    if sha in ("", "unknown"):
        raise ValueError("wheel has no commit id")
    if ci and info.get("dirty"):
        raise ValueError("refusing a dirty wheel on CI")


def _run(argv: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print("RUN " + " ".join(argv[:6]), flush=True)
    subprocess.run(argv, cwd=cwd, env=env, check=True)


def build_and_install(root: Path = ROOT, *, runner=_run) -> Path:
    """Copy both tested wheels into dist; return the adapter path for compatibility."""
    started = time.perf_counter()
    work = Path(tempfile.mkdtemp(prefix="hm-wheel-"))
    try:
        build_venv = work / "build"
        install_venv = work / "install"
        core_venv = work / "core-install"
        runner([sys.executable, "-m", "venv", str(build_venv)])
        build_py = build_venv / "bin" / "python"
        runner([str(build_py), "-m", "pip", "install", "build"])
        wheel_dir = work / "wheels"
        core_source = work / "core-source"
        runner([str(build_py), str(root / "packaging/build_core.py"), "--output", str(core_source)], cwd=work)
        runner([str(build_py), "-m", "build", "--wheel", "--outdir", str(wheel_dir), str(core_source)], cwd=work)
        runner([str(build_py), "-m", "build", "--wheel", "--outdir", str(wheel_dir)], cwd=root)
        wheels = sorted(wheel_dir.glob("*.whl"))
        core_wheel, adapter_wheel = inspect_split_wheels(wheels)
        with ZipFile(core_wheel) as archive:
            print(json.dumps({"event": "core_wheel", "artifact": core_wheel.name,
                              "sha256": hashlib.sha256(core_wheel.read_bytes()).hexdigest(),
                              "files": sorted(archive.namelist())}), flush=True)
        runner([sys.executable, "-m", "venv", str(core_venv)])
        core_py = core_venv / "bin" / "python"
        runner([str(core_py), "-m", "pip", "install", str(core_wheel)])
        core_smoke = (
            "import importlib.util; "
            "assert importlib.util.find_spec('hermes_librarian') is None; "
            "assert importlib.util.find_spec('hermes_memory') is None; "
            + CORE_SMOKE + "\nassert 'site-packages' in castellan_mem.__file__\n"
        )
        runner([str(core_py), "-I", "-c", core_smoke], cwd=work, env=install_env(work))
        runner([str(core_py), "-m", "pip", "check"])
        proof = work / "prove_castellan_clean_install.py"
        shutil.copy2(Path(__file__).with_name(proof.name), proof)
        proof_env = install_env(work)
        proof_env["HOME"] = str(work / "proof-home")
        Path(proof_env["HOME"]).mkdir()
        runner([str(core_py), "-I", str(proof)], cwd=work, env=proof_env)
        runner([sys.executable, "-m", "venv", str(install_venv)])
        install_py = install_venv / "bin" / "python"
        runner([str(install_py), "-m", "pip", "install", "--find-links", str(wheel_dir), str(adapter_wheel), str(core_wheel)])
        runner([str(install_py), "-m", "pip", "check"])
        runner([str(install_py), "-I", "-c", SMOKE], cwd=work, env=install_env(work))
        dest_dir = root / "dist"
        dest_dir.mkdir(exist_ok=True)
        for old in dest_dir.glob("*.whl"):
            old.unlink()
        for artifact in (core_wheel, adapter_wheel):
            copied = dest_dir / artifact.name
            shutil.copy2(artifact, copied)
            if copied.read_bytes() != artifact.read_bytes():
                raise RuntimeError("copied wheel does not match the installed wheel")
            print(f"WHEEL {copied}")
        dest = dest_dir / adapter_wheel.name
        elapsed = time.perf_counter() - started
        print(f"wheel_install_seconds={elapsed:.1f}")
        return dest
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for rel in ("src/hermes_librarian/_bundle", "hermes_librarian.egg-info", "src/hermes_librarian.egg-info"):
            generated = root / rel
            if generated.is_dir():
                shutil.rmtree(generated, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    del argv
    try:
        build_and_install()
    except (subprocess.CalledProcessError, OSError, RuntimeError, ValueError) as exc:
        print(f"FAIL wheel install: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
