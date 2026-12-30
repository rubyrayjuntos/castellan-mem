"""Stage 4 regressions run in the ordinary (non-integration) CI suite.

Doubles here enforce no-I/O and SQL boundaries; disposable wheel E2E supplies
real database/schema/data evidence in scripts/prove_castellan_stage4.py.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from castellan_mem import AuthorityPolicy, CastellanConfig, SecretStr, lifecycle, open_castellan
from castellan_mem.schema import REQUIRED_MIGRATION_VERSIONS


def test_import_and_construction_are_inert_in_fresh_interpreter(tmp_path):
    probe = r'''
import asyncio, json, sys
sys.path.insert(0, sys.argv[1])
attempts = []
def audit(event, args):
    forbidden = event in {"socket.connect", "socket.bind", "subprocess.Popen", "os.system", "os.mkdir", "os.remove", "os.rename"}
    if event == "open":
        path, mode, flags = args
        forbidden = bool(isinstance(mode, str) and any(c in mode for c in "wax+"))
        forbidden |= bool(isinstance(flags, int) and flags & (1 | 2 | 64 | 512 | 1024))
        if isinstance(path, str):
            forbidden |= path.endswith(("/.env", "/.hermes/config.yaml", "/.hermes/.env"))
    if forbidden:
        attempts.append(event)
        raise RuntimeError("unexpected I/O: " + event)
sys.addaudithook(audit)
from castellan_mem import AuthorityPolicy, CastellanConfig, SecretStr, open_castellan
from castellan_mem import db_cli
from castellan_mem.storage import _StorageContext
from castellan_mem.lifecycle import CastellanHandle
policy = AuthorityPolicy()
caller = policy.issue_subject("inert")
policy.grant(caller, owner="inert", scope="notes", actions=("open",))
config = CastellanConfig(password=SecretStr("inert-probe"))
context = policy.authorize(caller, principal="inert", owner="inert", scope="notes", action="open")
store = _StorageContext(None, graph_name=config.graph, embed_model=config.embed_model,
                        embed_dim=config.embed_dim, hnsw_ef_search=config.hnsw_ef_search)
handle = CastellanHandle(context, policy, store, config=config)
manager = open_castellan(config=config, policy=policy, caller=caller, version="0.1", principal="inert", owner="inert", scope="notes")
assert handle.is_open
assert handle._embedder is None and handle._write_engine is None
assert attempts == [], attempts
print(json.dumps({"attempts": attempts, "constructed": True}))
'''
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", probe, str(Path(__file__).resolve().parents[1] / "src")],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"attempts": [], "constructed": True}


@pytest.mark.asyncio
async def test_authorized_open_only_reads_schema_and_never_provisions(monkeypatch):
    queries = []

    class Connection:
        async def fetch(self, query, *args):
            queries.append(query)
            assert query.lstrip().upper().startswith("SELECT"), query
            if "migration_history" in query:
                return [{"version": v} for v in REQUIRED_MIGRATION_VERSIONS]
            pytest.fail("unexpected schema query")

        async def fetchval(self, query, *args):
            queries.append(query)
            assert query.lstrip().upper().startswith("SELECT"), query
            assert "information_schema.columns" in query
            return 2

    class Acquisition:
        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *args):
            pass

    class Pool:
        closed = False

        def acquire(self):
            return Acquisition()

        async def close(self):
            self.closed = True

    pool = Pool()

    async def open_pool(config):
        return pool

    def forbidden(*args, **kwargs):
        pytest.fail("open attempted provisioning/model loading")

    from castellan_mem import db_cli
    for name in ("setup_database", "create_database", "upgrade_database"):
        monkeypatch.setattr(db_cli, name, forbidden)
    monkeypatch.setattr(lifecycle, "get_shared_embedder", forbidden)
    monkeypatch.setattr(lifecycle, "_open_pool", open_pool)
    policy = AuthorityPolicy()
    caller = policy.issue_subject("stage4")
    policy.grant(caller, owner="stage4", scope="notes", actions=("open",))
    tasks = set(asyncio.all_tasks())
    async with open_castellan(config=CastellanConfig(password=SecretStr("inert-probe")), policy=policy, caller=caller,
                              version="0.1", principal="stage4", owner="stage4", scope="notes") as handle:
        assert handle._embedder is None and handle._write_engine is None
    assert pool.closed
    assert set(asyncio.all_tasks()) == tasks
    assert len(queries) == 2
    assert "migration_history" in queries[0]
    assert "information_schema.columns" in queries[1]
