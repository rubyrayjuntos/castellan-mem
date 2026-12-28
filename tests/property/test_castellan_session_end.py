"""Model-based properties for the per-session end boundary (#387)."""
from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from castellan_mem import AccessDenied, AuthorityPolicy, end_session, record_turn
from castellan_mem.lifecycle import CastellanHandle


class _Drain:
    def __init__(self, *, joined: bool = True, pending: int = 0) -> None:
        self.joined = joined
        self.pending = pending
        self.calls = 0

    async def drain(self, deadline_s: float):
        self.calls += 1
        return type(
            "DrainResult", (), {"joined": self.joined, "pending": self.pending}
        )()


class _Extraction:
    def __init__(self, owner_calls: list[tuple[str, str]]) -> None:
        self.owner_calls = owner_calls

    async def flush_session(self, owner: str, session_id: str) -> dict[str, int]:
        self.owner_calls.append((owner, session_id))
        return {"flushed": 1, "work_jobs": 1}


def _handle(owner: str, actions: set[str] | None = None):
    policy = AuthorityPolicy()
    caller = policy.issue_subject("property-client")
    granted = actions or {"open", "end_session", "record_turn"}
    policy.grant(caller, owner=owner, scope="notes", actions=granted)
    context = policy.authorize(
        caller, owner=owner, scope="notes", action="open", principal="property"
    )
    handle = CastellanHandle(replace(context, version="0.1"), policy, object())
    return policy, caller, handle


@settings(max_examples=200, deadline=None)
@given(st.text(min_size=1, max_size=12, alphabet="abc123-"))
@pytest.mark.asyncio
async def test_end_session_never_closes_runtime(session_id: str) -> None:
    _policy, caller, handle = _handle("owner-a")
    handle._write_engine = _Drain()
    handle._extraction_engine = _Extraction([])

    result = await end_session(handle, caller, session_id=session_id, timeout_ms=1000)

    assert result.status == "complete"
    assert handle.is_open


@settings(max_examples=200, deadline=None)
@given(st.sampled_from(["owner-a", "owner-b"]))
@pytest.mark.asyncio
async def test_end_session_requires_explicit_permission(owner: str) -> None:
    _policy, caller, handle = _handle(owner, actions={"open"})
    with pytest.raises(AccessDenied):
        await end_session(handle, caller, session_id="session-1", timeout_ms=1000)
    assert handle.is_open


@settings(max_examples=200, deadline=None)
@given(st.text(min_size=1, max_size=12, alphabet="abc123-"))
@pytest.mark.asyncio
async def test_end_session_retry_is_idempotent(session_id: str) -> None:
    _policy, caller, handle = _handle("owner-a")
    drain = _Drain()
    calls: list[tuple[str, str]] = []
    handle._write_engine = drain
    handle._extraction_engine = _Extraction(calls)

    first = await end_session(handle, caller, session_id=session_id, timeout_ms=1000)
    second = await end_session(handle, caller, session_id=session_id, timeout_ms=1000)

    assert first == second
    assert drain.calls == 2
    assert calls == [("owner-a", session_id), ("owner-a", session_id)]
    assert handle.is_open


@settings(max_examples=200, deadline=None)
@given(st.integers(min_value=1, max_value=1000))
@pytest.mark.asyncio
async def test_end_session_timeout_is_never_reported_complete(timeout_ms: int) -> None:
    _policy, caller, handle = _handle("owner-a")
    handle._write_engine = _Drain(joined=False, pending=2)
    handle._extraction_engine = _Extraction([])

    result = await end_session(
        handle, caller, session_id="session-1", timeout_ms=timeout_ms
    )

    assert result.status == "incomplete"
    assert result.timed_out
    assert result.pending_writes == 2
    assert handle.is_open


@settings(max_examples=200, deadline=None)
@given(
    st.tuples(
        st.text(min_size=1, max_size=10, alphabet="ab12"),
        st.text(min_size=1, max_size=10, alphabet="cd34"),
    )
)
@pytest.mark.asyncio
async def test_new_session_can_start_after_end(pair: tuple[str, str]) -> None:
    first_id, second_id = pair
    _policy, caller, handle = _handle("owner-a")
    handle._write_engine = _Drain()
    calls: list[tuple[str, str]] = []
    handle._extraction_engine = _Extraction(calls)

    first = await end_session(handle, caller, session_id=first_id, timeout_ms=1000)
    second = await end_session(handle, caller, session_id=second_id, timeout_ms=1000)

    assert first.status == second.status == "complete"
    assert handle.is_open
    assert calls == [("owner-a", first_id), ("owner-a", second_id)]


@settings(max_examples=200, deadline=None)
@given(st.sampled_from(["session-a", "session-b", "session-c"]))
@pytest.mark.asyncio
async def test_end_session_passes_only_bound_owner_to_extraction(session_id: str) -> None:
    _policy_a, caller_a, handle_a = _handle("owner-a")
    _policy_b, _caller_b, handle_b = _handle("owner-b")
    calls: list[tuple[str, str]] = []
    handle_a._write_engine = _Drain()
    handle_b._write_engine = _Drain()
    handle_a._extraction_engine = _Extraction(calls)
    handle_b._extraction_engine = _Extraction(calls)

    await end_session(handle_a, caller_a, session_id=session_id, timeout_ms=1000)

    assert calls == [("owner-a", session_id)]
    assert handle_a.is_open and handle_b.is_open


class _SequenceEngine(_Drain):
    def __init__(self) -> None:
        super().__init__()
        self.saved: list[str] = []

    async def enqueue(self, item: dict, *, admitted: bool = True):
        if admitted:
            self.saved.append(str(item["session_id"]))
            return type(
                "Admission", (), {"status": "admitted", "op_id": "op", "reason": ""}
            )()
        return type(
            "Admission", (), {"status": "refused", "op_id": "", "reason": "gate"}
        )()


SEQUENCE_OPS = st.lists(
    st.sampled_from(["save", "end", "retry", "new"]), min_size=1, max_size=30
)


@settings(max_examples=200, deadline=None)
@given(SEQUENCE_OPS)
@pytest.mark.asyncio
async def test_save_end_retry_new_orders_preserve_session_boundary(operations: list[str]) -> None:
    """Generate operation orderings, not only input values, for #387's proof."""
    _policy, caller, handle = _handle("owner-a")
    engine = _SequenceEngine()
    calls: list[tuple[str, str]] = []
    handle._write_engine = engine
    handle._extraction_engine = _Extraction(calls)
    active = "session-a"
    session_counter = 0

    for operation in operations:
        if operation == "new":
            session_counter += 1
            active = f"session-{session_counter}"
        elif operation == "save":
            result = await record_turn(
                handle,
                caller,
                session_id=active,
                user_content=f"The durable marker for {active} is session continuity.",
                assistant_content="The session continuity marker was recorded safely.",
            )
            assert result.status == "admitted"
        else:
            result = await end_session(
                handle, caller, session_id=active, timeout_ms=1000
            )
            assert result.status == "complete"
            assert result.session_id == active

    assert handle.is_open
    assert all(session in {"session-a", *[f"session-{n}" for n in range(1, session_counter + 1)]}
               for session in engine.saved)
    assert all(owner == "owner-a" for owner, _session in calls)
