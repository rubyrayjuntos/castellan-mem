"""Adapter-owned profile actions, callable by the future common installer (#383).

No permanent adapter CLI: scripts/hermes_adapter_profile.py is the temporary
jobs 3–4 development driver, removed when job 5 wires the common front door.
These actions install no database and never restart a host.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

import yaml

from .config import profile_home, read_document

SHIM = '"""Castellan MemoryProvider registration shim."""\nfrom castellan_hermes import register\n'
MANIFEST = ".castellan-adapter-install.json"


def _paths(home: str | Path) -> tuple[Path, Path, Path, Path]:
    raw = Path(home)
    if not raw.is_absolute():
        raise ValueError("explicit absolute hermes_home required")
    # Refuse symlinked homes/parents: no installation may escape the chosen profile.
    for path in (raw, *raw.parents):
        if path.is_symlink():
            raise ValueError("symlinked profile paths refused")
    home = profile_home(raw)
    config, manifest, plugin = home / "config.yaml", home / MANIFEST, home / "plugins/castellan"
    for path in (config, manifest, home / "plugins", plugin, plugin / "__init__.py"):
        if path.is_symlink():
            raise ValueError("symlinked adapter/config paths refused")
    return home, config, manifest, plugin


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".castellan-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def install(home: str | Path) -> None:
    home, config, manifest, plugin = _paths(home)
    document = read_document(config)
    memory = document.setdefault("memory", {})
    if not isinstance(memory, dict):
        raise ValueError("memory configuration must be a mapping")
    expected = hashlib.sha256(SHIM.encode()).hexdigest()
    if manifest.exists():
        record = json.loads(manifest.read_text())
        if record.get("shim_sha256") != expected:
            raise ValueError("unknown adapter installation manifest")
    else:
        if plugin.exists():
            raise ValueError("refusing to replace an unmanaged plugin directory")
        record = {"shim_sha256": expected, "had_provider": "provider" in memory,
                  "previous_provider": memory.get("provider")}
        _atomic(manifest, json.dumps(record, sort_keys=True) + "\n")
    if plugin.exists() and (not (plugin / "__init__.py").is_file()
                            or (plugin / "__init__.py").read_text() != SHIM):
        raise ValueError("installed adapter shim changed; refusing overwrite")
    _atomic(plugin / "__init__.py", SHIM)
    memory["provider"] = "castellan"
    _atomic(config, yaml.safe_dump(document, sort_keys=False))


def uninstall(home: str | Path) -> None:
    _, config, manifest, plugin = _paths(home)
    if not manifest.exists():
        return
    record = json.loads(manifest.read_text())
    shim = plugin / "__init__.py"
    if record.get("shim_sha256") != hashlib.sha256(SHIM.encode()).hexdigest():
        raise ValueError("unknown adapter installation manifest")
    if shim.exists() and shim.read_text() != SHIM:
        raise ValueError("installed adapter shim changed; refusing removal")
    document = read_document(config)
    memory = document.get("memory", {})
    if not isinstance(memory, dict):
        raise ValueError("memory configuration must be a mapping")
    # Preserve changes made by the owner while installed, including another selection.
    if memory.get("provider") == "castellan":
        if record["had_provider"]:
            memory["provider"] = record["previous_provider"]
        else:
            memory.pop("provider", None)
        _atomic(config, yaml.safe_dump(document, sort_keys=False))
    shim.unlink(missing_ok=True)
    if plugin.is_dir():
        # Python can create a cache when loading the shim; remove only that cache.
        import shutil
        cache = plugin / "__pycache__"
        if cache.is_dir() and not cache.is_symlink():
            shutil.rmtree(cache)
        if not any(plugin.iterdir()):
            plugin.rmdir()
    manifest.unlink()
