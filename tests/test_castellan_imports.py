"""Castellan must open and close without any Hermes host, MCP SDK, or model/LLM dependency.

Blocked modules are refused by a meta-path finder that also RECORDS every attempt,
so a fallback that swallows ImportError still fails the test.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from castellan.lifecycle import _verify_embed_version_columns

REPO = Path(__file__).resolve().parents[1]
SRC_CASTELLAN = REPO / "src" / "castellan"

BLOCKED = (
    "agent",
    "hermes_agent",
    "mcp",
    "fastembed",
    "openai",
    "tiktoken",
    "hermes_librarian",
)

PROBE = r"""
import asyncio, json, sys, types
BLOCKED = %r
sys.path.insert(0, %r)
attempts = []
class Blocker:
    def find_spec(self, name, path=None, target=None):
        if any(name == b or name.startswith(b + ".") for b in BLOCKED):
            attempts.append(name)
            raise ImportError("blocked for castellan isolation test: " + name)
        return None
sys.meta_path.insert(0, Blocker())
asyncpg = types.ModuleType("asyncpg")
async def no_database(**kwargs):
    raise OSError("no database for import-boundary probe")
asyncpg.create_pool = no_database
sys.modules["asyncpg"] = asyncpg
from castellan import AuthorityPolicy, CastellanConfig, open_castellan
from castellan.errors import StorageUnavailable
policy = AuthorityPolicy()
caller = policy.issue_subject("probe-app")
policy.grant(caller, owner="owner-a", scope="notes", actions=frozenset({"open"}))
cfg = CastellanConfig.from_environment(
    {"CASTELLAN_PG_PASSWORD": "probe-password-0123456789"},
    port=1, database="hermes_test", open_timeout_s=3,
)
async def main():
    try:
        async with open_castellan(config=cfg, policy=policy, caller=caller, version="0.1",
                                  principal="probe", owner="owner-a", scope="notes"):
            pass
        outcome = "opened"
    except StorageUnavailable:
        outcome = "storage_unavailable"
    print(json.dumps({"attempts": attempts, "outcome": outcome}))
asyncio.run(main())
""" % (BLOCKED, str(REPO / "src"))


class _ColumnCheckPool:
    def __init__(self, count: int) -> None:
        self.count = count

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def fetchval(self, query: str) -> int:
        assert "information_schema.columns" in query
        assert "table_name = 'conversations'" in query
        return self.count


async def test_core_embed_column_check_preserves_schema_guard() -> None:
    await _verify_embed_version_columns(_ColumnCheckPool(2))
    with pytest.raises(RuntimeError, match="required embed version columns"):
        await _verify_embed_version_columns(_ColumnCheckPool(1))


def test_open_path_imports_no_host_or_model_dependency(tmp_path) -> None:
    env = {"PATH": "/usr/bin:/bin"}
    proc = subprocess.run(
        [sys.executable, "-I", "-c", PROBE],
        cwd=tmp_path,  # outside the checkout
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["attempts"] == []
    assert result["outcome"] == "storage_unavailable"


def test_castellan_sources_have_no_reverse_dependencies() -> None:
    forbidden = re.compile(
        r"^\s*(?:from|import)\s+(agent|hermes_agent|mcp|fastembed|openai|tiktoken|"
        r"hermes_librarian\.(store|schema_guard|provider|config|embed|librarian_install|install_cli))\b",
        re.M,
    )
    offenders = []
    for path in SRC_CASTELLAN.rglob("*.py"):
        for m in forbidden.finditer(path.read_text(encoding="utf-8")):
            offenders.append(f"{path.relative_to(REPO)}: {m.group(0).strip()}")
    assert offenders == []
