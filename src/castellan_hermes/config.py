"""Profile-owned adapter configuration; no ambient home or credential fallback."""
from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import yaml

import castellan_mem as core

CORE_KEYS = frozenset(f.name for f in fields(core.CastellanConfig)) - {"password", "embed_key"}
ADAPTER_KEYS = frozenset({"owner", "scope", "tiered_injection_enabled", "remove_memory", "core"})


def profile_home(value: str | Path) -> Path:
    if not value or not Path(value).is_absolute():
        raise ValueError("an explicit absolute hermes_home is required")
    return Path(value).resolve()


def read_document(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("configuration must be a mapping")
    return value


def validate(values: dict[str, Any]) -> None:
    if set(values) - ADAPTER_KEYS:
        raise ValueError("unsupported adapter settings")
    for name in ("tiered_injection_enabled", "remove_memory"):
        if name in values and type(values[name]) is not bool:
            raise ValueError(f"{name} must be boolean")
    for name in ("owner", "scope"):
        if name in values and (not isinstance(values[name], str) or not values[name].strip()):
            raise ValueError(f"{name} must be nonblank")
    options = values.get("core", {})
    if not isinstance(options, dict) or set(options) - CORE_KEYS:
        raise ValueError("unsupported core configuration (credentials belong in the profile .env)")
    # Validate the complete public configuration without reading a credential or opening resources.
    try:
        config = core.CastellanConfig(password=core.SecretStr("validation-only"), **options)
    except core.ConfigError as exc:
        raise ValueError("invalid public core configuration") from exc
    if config.port in {5450, 5452, 5461}:
        raise ValueError("reserved database port refused")


@dataclass(frozen=True)
class Settings:
    home: Path
    owner: str
    scope: str
    tiered_injection_enabled: bool = True
    remove_memory: bool = True


def load(home: str | Path, identity: str = "default") -> tuple[Settings, dict[str, Any]]:
    home = profile_home(home)
    values = read_document(home / "castellan.yaml")
    validate(values)
    # The legacy flag is the same tool-exposure gate, not a second core settings object.
    legacy = read_document(home / "config.yaml")
    legacy = legacy.get("hermes_librarian", legacy.get("hybrid_age", {}))
    if not isinstance(legacy, dict):
        raise ValueError("legacy memory configuration must be a mapping")
    tiered = values.get("tiered_injection_enabled", legacy.get("tiered_injection", True))
    if type(tiered) is not bool:
        raise ValueError("tiered injection flag must be boolean")
    return Settings(home, values.get("owner", identity), values.get("scope", "memory"),
                    tiered, values.get("remove_memory", True)), values.get("core", {})


def core_config(home: Path, options: dict[str, Any]) -> core.CastellanConfig:
    from dotenv import dotenv_values

    # Deliberately no os.environ/global secret fallback and no interpolation against it.
    secrets = dotenv_values(home / ".env", interpolate=False)
    password = secrets.get("CASTELLAN_PG_PASSWORD")
    if not password:
        raise ValueError("profile .env must define CASTELLAN_PG_PASSWORD")
    kwargs = dict(options)
    if secrets.get("CASTELLAN_EMBED_KEY"):
        kwargs["embed_key"] = core.SecretStr(secrets["CASTELLAN_EMBED_KEY"])
    return core.CastellanConfig(password=core.SecretStr(password), **kwargs)
