"""Host contract parity using the real supported Hermes host, public-core doubles.

Run explicitly with the pinned v1.1.2 host; 0.19.0 is only the ABC map contract.
Doubles isolate translation/failure/concurrency cases, not persistence acceptance;
the real-wheel/database proof is scripts/prove_hermes_adapter.py.
"""
from __future__ import annotations

import ast
import json
import threading
import time
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.hermes_contract


@contextmanager
def hermes_home_override(home):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    token = set_hermes_home_override(home)
    try:
        yield
    finally:
        reset_hermes_home_override(token)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    import castellan_mem as core
    from castellan_hermes.provider import CastellanMemoryProvider

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    calls = []

    @asynccontextmanager
    async def opened(**kwargs):
        calls.append(("open", kwargs))
        yield object()
        calls.append(("close", {}))

    async def call(handle, caller, **kwargs):
        calls.append(("call", {"caller": caller, **kwargs}))
        return SimpleNamespace(status="admitted", to_dict=lambda: {"status": "admitted"})

    monkeypatch.setattr(core, "open_castellan", opened)
    for name in ("record_turn", "mutate_memory", "flush", "end_session"):
        monkeypatch.setattr(core, name, call)
    provider = CastellanMemoryProvider()
    config = core.CastellanConfig(password=core.SecretStr("disposable-test-only"))
    with hermes_home_override(tmp_path):
        assert provider.is_available(), provider.unavailable_reason()
        provider.initialize("first", hermes_home=str(tmp_path), agent_identity="alice", config=config)
        yield provider, calls, config
        provider.shutdown()


def barrier(provider):
    provider.on_session_end([])


def test_name_is_available_initialize_shutdown(runtime):
    provider, calls, config = runtime
    assert provider.name == "castellan"
    assert calls[0][0] == "open"
    assert calls[0][1]["owner"] == calls[0][1]["principal"] == "alice"
    provider.initialize("again", hermes_home=str(provider._home), config=config, agent_identity="alice")
    provider.shutdown()
    provider.shutdown()
    assert [c[0] for c in calls].count("open") == [c[0] for c in calls].count("close") == 2


def test_register_is_fresh_and_system_block_is_static(runtime):
    from castellan_hermes import register
    collected = []
    ctx = SimpleNamespace(register_memory_provider=collected.append)
    register(ctx)
    register(ctx)
    assert collected[0] is not collected[1]
    assert runtime[0].system_prompt_block() == ""


def test_sync_turn_ingress_owner_and_session_switch(runtime):
    provider, calls, _ = runtime
    provider.sync_turn("The amber kite is in the attic.", "Noted.", session_id="first")
    provider.on_session_switch("second", parent_session_id="first", reset=True, rewound=True)
    provider.sync_turn("The blue kite is in the cellar.", "Noted.", session_id="second")
    barrier(provider)
    written = [v for _, v in calls if "user_content" in v]
    assert [v["session_id"] for v in written] == ["first", "second"]
    assert all(v["caller"] is calls[0][1]["caller"] for v in written)
    before = len(calls)
    provider.sync_turn("wrong session", "must not persist", session_id="first")
    time.sleep(0.03)
    assert len(calls) == before


def test_nonprimary_and_crossprofile_write_refusal(runtime, tmp_path):
    provider, calls, _ = runtime
    before = len(calls)
    with hermes_home_override(tmp_path / "foreign"):
        provider.sync_turn("foreign", "refused")
        provider.on_memory_write("add", "memory", "foreign")
    provider._context = "subagent"
    provider.sync_turn("fork", "refused")
    provider.on_memory_write("add", "memory", "fork")
    assert len(calls) == before
    assert provider.last_status["sync_turn"]["status"] == "refused"


def test_two_profiles_interleave_without_state_bleed(runtime, tmp_path):
    from castellan_hermes.provider import CastellanMemoryProvider

    alice, calls, config = runtime
    bob_home = tmp_path / "bob"
    bob_home.mkdir()
    bob = CastellanMemoryProvider()
    with hermes_home_override(bob_home):
        bob.initialize("bob-session", hermes_home=str(bob_home), agent_identity="bob", config=config)

    def write(provider, home, text):
        with hermes_home_override(home):
            provider.sync_turn(text, "Noted")
            barrier(provider)

    threads = [threading.Thread(target=write, args=(alice, tmp_path, "alice-only")),
               threading.Thread(target=write, args=(bob, bob_home, "bob-only"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    written = {v["user_content"]: (v["caller"].subject_id, v["session_id"])
               for _, v in calls if "user_content" in v}
    assert written == {"alice-only": ("alice", "first"), "bob-only": ("bob", "bob-session")}
    assert alice._bridge is not bob._bridge and alice._bound is not bob._bound
    with pytest.raises(ValueError, match="another profile"):
        alice.initialize("wrong", hermes_home=str(bob_home), config=config)
    bob.shutdown()


def test_recursive_redaction_before_storage(runtime):
    provider, calls, _ = runtime
    fake = "https://demo:disposable-password@example.org/private"
    provider.sync_turn(fake, "Noted", messages=[{"role": "user", "content": fake}])
    provider.on_memory_write("add", "memory", fake, {"previous_content": fake})
    barrier(provider)
    serialized = repr(calls[1:])
    assert "disposable-password" not in serialized


def test_on_memory_write_removal_permission_and_maintenance(runtime):
    import castellan_mem as core
    provider, calls, _ = runtime
    owner = calls[0][1]
    policy, caller = owner["policy"], owner["caller"]
    policy.authorize(caller, owner="alice", scope="memory", action="remove_memory")
    with pytest.raises(core.AccessDenied):
        policy.authorize(caller, owner="alice", scope="memory", action="delete_spans")
    with pytest.raises(core.AccessDenied):
        policy.authorize(caller, owner="alice", scope="memory", action="compact_concepts")
    provider.on_memory_write("remove", "memory", "", {"previous_content": "only this exact note"})
    barrier(provider)
    mutations = [v for _, v in calls if v.get("action") == "remove"]
    assert len(mutations) == 1
    assert mutations[0]["metadata"]["previous_content"] == "only this exact note"
    assert mutations[0]["target"] == "memory"
    provider.on_memory_write("delete_history", "memory", "")
    assert provider.last_status["mutate_memory"]["status"] == "refused"


def test_owner_can_disable_note_removal(runtime):
    from dataclasses import replace
    provider, calls, _ = runtime
    provider._settings = replace(provider._settings, remove_memory=False)
    provider.on_memory_write("remove", "memory", "note")
    assert provider.last_status["mutate_memory"]["code"] == "remove_memory_disabled"
    assert not any(v.get("action") == "remove" for _, v in calls)


def test_prefetch_queue_recall_status_and_cap(runtime, monkeypatch):
    from agent.context_engine.contract import MEMORY_CONTEXT_MAX_CHARS, sanitize_memory_context

    import castellan_mem as core
    provider, _, _ = runtime
    rendered = '<memory><span id="1">An amber kite is in the attic.</span></memory>'

    async def recall(*args, **kwargs):
        return SimpleNamespace(status="ok", rendered_evidence=rendered + "\n", recall_count=1)

    monkeypatch.setattr(core, "prefetch", recall)
    provider.queue_prefetch("amber kite", session_id="first")
    assert provider.prefetch("amber kite", session_id="first") == rendered
    assert provider.recall_status().count == 1
    assert MEMORY_CONTEXT_MAX_CHARS == 6000
    assert len(sanitize_memory_context(rendered)) == len(rendered)
    rendered = "x" * 6001
    assert provider.prefetch("too long") == ""
    assert provider.recall_status() is None
    assert provider.last_status["prefetch"]["code"] == "unsafe_rendering"


@given(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .", min_size=1, max_size=6100))
def test_sanitize_length_invariant_for_every_admitted_block(body):
    from agent.context_engine.contract import sanitize_memory_context
    rendered = '<memory><span id="1">' + body + '</span></memory>'
    if len(rendered) <= 6000:
        assert len(sanitize_memory_context(rendered)) == len(rendered)
    else:
        assert len(sanitize_memory_context(rendered)) < len(rendered)


def test_get_tool_schemas_handle_tool_call_budget_and_tiered_setting(runtime, monkeypatch):
    import castellan_mem as core
    provider, _, _ = runtime
    assert {x["name"] for x in provider.get_tool_schemas()} == {"memory_get", "memory_search"}

    async def tool(*args, **kwargs):
        return SimpleNamespace(payload={"result": "body", "truncated": [{"next_offset": 10}]})

    monkeypatch.setattr(core, "get_memory", tool)
    monkeypatch.setattr(core, "search_memory", tool)
    assert json.loads(provider.handle_tool_call("memory_get", {"ids": ["1"]}))["truncated"]
    assert json.loads(provider.handle_tool_call("memory_search", {"query": "kite"}))["result"] == "body"
    assert json.loads(provider.handle_tool_call("maintenance", {}))["error"] == "unsupported_tool"
    assert json.loads(provider.handle_tool_call("memory_get", {"ids": ["1"], "owner": "other"}))["error"]
    provider.on_turn_start(2, "new turn")
    for _ in range(5):
        provider.handle_tool_call("memory_get", {"ids": ["1"]})
    assert json.loads(provider.handle_tool_call("memory_get", {"ids": ["1"]}))["error"] == "tool_budget_exceeded"
    from dataclasses import replace
    provider._settings = replace(provider._settings, tiered_injection_enabled=False)
    assert provider.get_tool_schemas() == []
    assert json.loads(provider.handle_tool_call("memory_search", {"query": "kite"}))["error"] == "tools_disabled"


def test_on_pre_compress_on_delegation_and_profile_hooks(runtime):
    provider, calls, _ = runtime
    before = len(calls)
    assert provider.on_pre_compress([]) == ""
    with pytest.raises(RuntimeError):
        provider.on_pre_compress([], require_checkpoint=True)
    provider.on_delegation("task", "result", child_session_id="child")
    provider.on_profile_created("new", str(provider._home))
    provider.on_profile_renamed("old", "new", str(provider._home))
    provider.bind_store(object())
    assert provider.identity_signature() == {}
    assert len(calls) == before


def test_get_config_schema_save_config_backup_paths(runtime):
    provider, _, _ = runtime
    assert {x["key"] for x in provider.get_config_schema()} >= {"owner", "scope", "remove_memory"}
    provider.save_config({"remove_memory": False}, str(provider._home))
    assert provider.read_config_fields(str(provider._home))["values"]["remove_memory"] is False
    provider.write_config_fields({"remove_memory": True}, str(provider._home))
    assert provider.backup_paths() == []
    with pytest.raises(ValueError):
        provider.save_config({"fake_setting": True}, str(provider._home))


def test_cold_prefetch_reuses_future_without_blocking_host(runtime, monkeypatch):
    import asyncio

    import castellan_mem as core
    provider, _, _ = runtime
    calls = []

    async def cold(*args, **kwargs):
        calls.append(kwargs)
        await asyncio.sleep(0.4)
        return SimpleNamespace(status="ok", rendered_evidence="<memory>cached</memory>", recall_count=1)

    monkeypatch.setattr(core, "prefetch", cold)
    started = time.monotonic()
    assert provider.prefetch("cold query") == ""
    assert time.monotonic() - started < 0.5
    provider._queued[2].result(timeout=2)
    assert provider.prefetch("cold query") == "<memory>cached</memory>"
    assert len(calls) == 1


def test_prefetch_failed_future_does_not_poison_later_calls(runtime, monkeypatch):
    import castellan_mem as core
    provider, _, _ = runtime
    calls = []

    async def flaky(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("disposable backend failure")
        return SimpleNamespace(status="ok", rendered_evidence="<memory>recovered</memory>", recall_count=1)

    monkeypatch.setattr(core, "prefetch", flaky)
    assert provider.prefetch("same query") == ""
    assert provider.prefetch("same query") == "<memory>recovered</memory>"
    assert len(calls) == 2


def test_bridge_stuck_gate_and_inflight_limit():
    from castellan_hermes.bridge import Bridge
    # Admission is deterministic under a controlled clock; no deliberately hung threads.
    bridge = object.__new__(Bridge)
    bridge._lock = threading.Lock()
    bridge._closing = threading.Event()
    bridge._dropped = False
    bridge._pending = {Future(): time.monotonic() for _ in range(16)}
    with pytest.raises(RuntimeError, match="in-flight"):
        bridge.submit("prefetch", query="kite")
    bridge._pending = {Future(): time.monotonic() - 31 for _ in range(4)}
    with pytest.raises(RuntimeError, match="stalled"):
        bridge.submit("prefetch", query="kite")
    assert bridge._dropped


def test_zero_database_public_api_imports_only():
    root = Path(__file__).parents[1] / "src/castellan_hermes"
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                name = node.module or ""
                assert name != "hermes_librarian"
                assert not name.startswith("castellan_mem.")
                assert not name.startswith(("psycopg", "asyncpg"))
            if isinstance(node, ast.Import):
                assert not any(x.name.startswith(("psycopg", "asyncpg", "hermes_librarian")) for x in node.names)
