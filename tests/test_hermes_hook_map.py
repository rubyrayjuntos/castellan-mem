"""Contract test for the Hermes 0.19.0 adapter hook map.

The CI job installs the exact Hermes contract package before running this test.
It intentionally fails when the package is absent: a skipped host-contract test
would make the adapter appear covered while checking only prose.
"""
from __future__ import annotations

import importlib.metadata
import inspect
import re
from pathlib import Path

import pytest

import castellan_mem

pytestmark = pytest.mark.hermes_contract

MAP = Path(__file__).parents[1] / "docs/specs/fragments/CASTELLAN-HERMES-HOOKS.md"
CONTRACT_VERSION = "0.19.0"

EXPECTED_CORE_SYMBOLS = (
    "open_castellan",
    "prefetch",
    "record_turn",
    "end_session",
    "mutate_memory",
    "search_memory",
    "get_memory",
    "flush",
)


def _map_methods() -> list[str]:
    text = MAP.read_text(encoding="utf-8")
    methods: list[str] = []
    in_identity_or_optional = False
    for line in text.splitlines():
        if line.startswith("## Identity and lifecycle") or line.startswith("## Optional lifecycle hooks") or line.startswith("## Configuration, profile"):
            in_identity_or_optional = True
        if in_identity_or_optional and line.startswith("| `"):
            match = re.match(r"\| `([^`(]+)(?:\([^`]*\))?` \|", line)
            if match:
                methods.append(match.group(1))
    return methods


def test_hook_map_matches_installed_hermes_contract() -> None:
    """Every public 0.19.0 MemoryProvider method has exactly one map row."""
    from agent.memory_provider import MemoryProvider

    version = importlib.metadata.version("hermes-agent")
    assert version == CONTRACT_VERSION, (
        f"hook-map test requires hermes-agent=={CONTRACT_VERSION}, found {version}; "
        "run it in the dedicated contract environment"
    )

    actual = [
        name
        for name, value in MemoryProvider.__dict__.items()
        if not name.startswith("_")
        and (inspect.isfunction(value) or isinstance(value, property))
    ]
    mapped = _map_methods()

    assert len(mapped) == len(set(mapped)), f"duplicate hook rows: {mapped}"
    assert set(mapped) == set(actual), {
        "missing_rows": sorted(set(actual) - set(mapped)),
        "extra_rows": sorted(set(mapped) - set(actual)),
    }


def test_hook_map_names_public_castellan_symbols() -> None:
    """The adapter map names only public operations that the core exports."""
    exported = set(getattr(castellan_mem, "__all__", ()))
    missing = [name for name in EXPECTED_CORE_SYMBOLS if name not in exported]
    assert not missing, f"public Castellan symbols missing from __all__: {missing}"

    text = MAP.read_text(encoding="utf-8")
    for name in EXPECTED_CORE_SYMBOLS:
        assert f"`{name}" in text, f"{name} is not mapped in {MAP}"


def test_new_adapter_refuses_unsafe_019_runtime_without_opening_core(monkeypatch) -> None:
    """0.19.0 is an ABC reference, not evidence of modern safety support."""
    from castellan_hermes import CastellanMemoryProvider

    def forbidden(**kwargs):
        raise AssertionError("availability must never open core resources")

    monkeypatch.setattr(castellan_mem, "open_castellan", forbidden)
    provider = CastellanMemoryProvider()
    assert not provider.is_available()
    assert "safety contracts" in provider.unavailable_reason()
    assert provider._bridge is None
