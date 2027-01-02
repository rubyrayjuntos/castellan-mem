"""Stage the optional Hermes adapter outside the checkout, like build_core.py."""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def stage(output: Path) -> Path:
    output = output.resolve()
    if output == ROOT or ROOT in output.parents:
        raise ValueError("Stage outside the checkout")
    output.mkdir(parents=True, exist_ok=False)
    shutil.copy2(ROOT / "packaging/hermes/pyproject.toml", output / "pyproject.toml")
    shutil.copy2(ROOT / "LICENSE", output / "LICENSE")
    shutil.copytree(ROOT / "src/castellan_hermes", output / "src/castellan_hermes",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    print(stage(parser.parse_args().output))
