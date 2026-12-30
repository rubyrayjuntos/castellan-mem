"""Stage a standalone core project, without modifying the checkout.

    python packaging/build_core.py --output /absolute/path/to/new/stage
    python -m build /absolute/path/to/new/stage --outdir dist/core

The staged directory and its sdist contain all core sources and runtime assets;
neither needs the checkout to build. Existing output directories are never overwritten.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "packaging" / "core"


def stage(output: Path) -> Path:
    output = output.resolve()
    if output == ROOT or ROOT in output.parents:
        raise ValueError("Stage outside the checkout to keep source and build trees separate")
    adapter = tomllib.loads((ROOT / "pyproject.toml").read_text())
    core = tomllib.loads((TEMPLATE / "pyproject.toml").read_text())
    version = core["project"]["version"]
    if adapter["project"]["version"] != version:
        raise ValueError("Core and adapter versions must match")
    if f"castellan-mem=={version}" not in adapter["project"]["dependencies"]:
        raise ValueError("Adapter must pin the exact core version")
    output.mkdir(parents=True, exist_ok=False)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "_bundle", "*.egg-info")
    for name in ("pyproject.toml", "setup.py", "MANIFEST.in"):
        shutil.copy2(TEMPLATE / name, output / name)
    for name in ("LICENSE", "hermes_build_info.py"):
        shutil.copy2(ROOT / name, output / name)
    shutil.copytree(ROOT / "src" / "castellan_mem", output / "src" / "castellan_mem", ignore=ignore)
    for name in ("sql/migrations", "modules"):
        shutil.copytree(ROOT / name, output / name, ignore=ignore)
    for name in ("scripts/migrate.py", "docker/Dockerfile"):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    spec = importlib.util.spec_from_file_location("hermes_build_info", ROOT / "hermes_build_info.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (output / module.PIN_FILE).write_text(json.dumps(module.build_info(ROOT)) + "\n", encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(stage(args.output))


if __name__ == "__main__":
    main()
