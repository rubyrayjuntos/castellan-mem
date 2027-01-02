"""Temporary #353 jobs 3–4 profile driver; replaced by common installer in job 5.

Run in the isolated environment with the real castellan-hermes wheel installed.
An explicit profile is mandatory. No database provisioning or host restart.
"""
import argparse
from pathlib import Path

from castellan_hermes.install import install, uninstall

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--hermes-home", type=Path, required=True)
    parser.add_argument("--sandbox-root", type=Path, required=True)
    args = parser.parse_args()
    import json
    root = args.sandbox_root.resolve()
    if (not root.name.startswith("hermes-adapter-proof-")
            or args.hermes_home.resolve() != root / "home/.hermes"
            or not (root / "ownership.json").is_file()):
        parser.error("development driver requires this proof's disposable profile")
    marker = json.loads((root / "ownership.json").read_text())
    if marker.get("port") in {5450, 5452, 5461} or marker.get("database") != "castellan_adapter_proof":
        parser.error("reserved or unowned database refused")
    {"install": install, "uninstall": uninstall}[args.action](args.hermes_home)
    print("Adapter profile action completed; host was not restarted")
