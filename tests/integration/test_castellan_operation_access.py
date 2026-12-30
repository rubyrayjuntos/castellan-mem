"""Real disposable-database permission gate proof for #421."""
from __future__ import annotations

from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest

import castellan_mem
from castellan_mem import AccessDenied, AuthorityPolicy, CastellanConfig, open_castellan
from castellan_mem.operations import OPERATIONS

pytestmark = pytest.mark.integration

ALIASES = {
    "expand_paths": "expand_paths_op",
    "install_module": "install_module_op",
    "set_module_enabled": "set_module_enabled_op",
}


def _config(hermes_test_dsn: str) -> CastellanConfig:
    parts = urlsplit(hermes_test_dsn)
    assert parts.hostname in ("127.0.0.1", "localhost", "::1")
    assert (parts.port or 5432) not in (5450, 5452, 5461)
    assert parts.path == "/hermes_test" and not parts.query and not parts.fragment
    assert parts.username and parts.password
    return CastellanConfig.from_environment(
        {"CASTELLAN_PG_PASSWORD": unquote(parts.password)},
        host=parts.hostname,
        port=parts.port or 5432,
        user=unquote(parts.username),
        database="hermes_test",
        application_name=f"castellan-access-{uuid4().hex[:8]}",
        open_timeout_s=15,
        close_timeout_s=10,
    )


def _call_kwargs(operation: str) -> dict:
    return {
        "remember": {"key": "k", "source": "test", "origin": "user", "text": "permission test", "at": "2026-12-28T00:00:00Z"},
        "status": {"receipt": "missing"},
        "recall": {"query": "permission", "max_items": 1, "max_bytes": 256},
        "get": {"ref": "missing"},
        "flush": {"timeout_ms": 100},
        "prefetch": {"query": "permission"},
        "record_turn": {"session_id": "access-test", "user_content": "permission test", "admitted": False},
        "end_session": {"session_id": "access-test", "timeout_ms": 100},
        "mutate_memory": {"action": "add", "target": "note", "content": "permission test", "admitted": False},
        "inspect_audit": {},
        "delete_spans": {"span_ids": []},
        "compact_concepts": {},
        "health": {},
        "verify": {"drain_wait_s": 0.1},
        "search_memory": {"query": "permission", "k": 1},
        "get_memory": {"ids": []},
        "expand_paths": {"seeds": [], "query": "permission"},
        "inspect_graph": {"kind": "neighbors"},
        "install_module": {"manifest_path": "missing", "repo_root": "."},
        "set_module_enabled": {"manifest_path": "missing", "enabled": False},
    }[operation]


async def test_every_registered_operation_refuses_without_its_permission(
    migrated_db, hermes_test_dsn
) -> None:
    """Each named operation is denied on a real opened Castellan handle."""
    owner = f"operation-access-{uuid4().hex}"
    policy = AuthorityPolicy()
    caller = policy.issue_subject("operation-access-test")
    policy.grant(caller, owner=owner, scope="memory", actions={"open"})

    async with open_castellan(
        config=_config(hermes_test_dsn),
        policy=policy,
        caller=caller,
        version="0.1",
        principal="integration",
        owner=owner,
        scope="memory",
    ) as handle:
        for operation in OPERATIONS:
            function = getattr(castellan_mem, ALIASES.get(operation, operation))
            with pytest.raises(AccessDenied):
                await function(handle, caller, **_call_kwargs(operation))


async def test_every_registered_operation_allows_with_its_permission(
    migrated_db, hermes_test_dsn
) -> None:
    """Each named operation passes its own gate on a real opened handle."""
    for operation in OPERATIONS:
        owner = f"operation-allow-{operation}-{uuid4().hex}"
        policy = AuthorityPolicy()
        caller = policy.issue_subject("operation-allow-test")
        policy.grant(
            caller, owner=owner, scope="memory", actions={"open", operation})
        async with open_castellan(
            config=_config(hermes_test_dsn),
            policy=policy,
            caller=caller,
            version="0.1",
            principal="integration",
            owner=owner,
            scope="memory",
        ) as handle:
            function = getattr(castellan_mem, ALIASES.get(operation, operation))
            try:
                await function(handle, caller, **_call_kwargs(operation))
            except AccessDenied:
                pytest.fail(f"{operation} rejected its own permission")
            except Exception:
                # Validation/storage outcomes are operation-specific; reaching
                # them proves the authorization gate was passed.
                pass
