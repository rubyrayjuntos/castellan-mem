"""Property proof for the dedicated note-removal permission (#420)."""
from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from castellan_mem import AccessDenied, AuthorityPolicy, CastellanHandle, mutate_memory


class Store:
    """Non-null store sentinel; denied/refused calls never reach storage."""


@st.composite
def permission_state(draw):
    return (
        draw(st.booleans()),
        draw(st.booleans()),
        draw(st.integers()),
    )


def make_handle(*, owner: str, allow_mutate: bool, allow_remove: bool):
    policy = AuthorityPolicy()
    caller = policy.issue_subject(f"caller-{owner}")
    actions = {"open"}
    if allow_mutate:
        actions.add("mutate_memory")
    if allow_remove:
        actions.add("remove_memory")
    policy.grant(caller, owner=owner, scope="notes", actions=actions)
    context = policy.authorize(
        caller, owner=owner, scope="notes", action="open", principal="property")
    handle = CastellanHandle(replace(context, version="0.1"), policy, Store())
    return policy, caller, handle


@settings(max_examples=200, deadline=None)
@given(permission_state())
@pytest.mark.asyncio
async def test_remove_succeeds_only_with_removal_permission(state) -> None:
    allow_mutate, allow_remove, _salt = state
    _policy, caller, handle = make_handle(
        owner="owner-a", allow_mutate=allow_mutate, allow_remove=allow_remove)
    if allow_remove:
        result = await mutate_memory(
            handle, caller, action="remove", target="note-1", content="",
            admitted=False)
        assert result.status == "refused"
    else:
        with pytest.raises(AccessDenied):
            await mutate_memory(
                handle, caller, action="remove", target="note-1", content="",
                admitted=False)


@settings(max_examples=200, deadline=None)
@given(st.tuples(st.booleans(), st.integers()))
@pytest.mark.asyncio
async def test_refused_remove_changes_no_authority_state(state) -> None:
    allow_mutate, _salt = state
    policy, caller, handle = make_handle(
        owner="owner-a", allow_mutate=allow_mutate, allow_remove=False)
    before = policy.revision
    with pytest.raises(AccessDenied):
        await mutate_memory(
            handle, caller, action="remove", target="note-1", content="",
            admitted=False)
    assert policy.revision == before


@settings(max_examples=200, deadline=None)
@given(st.tuples(st.booleans(), st.integers()))
@pytest.mark.asyncio
async def test_removal_toggle_does_not_change_add_permission(state) -> None:
    allow_remove, _salt = state
    _policy, caller, handle = make_handle(
        owner="owner-a", allow_mutate=True, allow_remove=allow_remove)
    result = await mutate_memory(
        handle, caller, action="add", target="note-1", content="note",
        admitted=False)
    assert result.status == "refused"


@settings(max_examples=200, deadline=None)
@given(st.tuples(st.booleans(), st.integers()))
@pytest.mark.asyncio
async def test_removal_permission_is_scoped_to_the_named_owner(state) -> None:
    allow_remove, _salt = state
    policy = AuthorityPolicy()
    caller = policy.issue_subject("caller")
    policy.grant(
        caller, owner="owner-a", scope="notes",
        actions={"open", "remove_memory"} if allow_remove else {"open"},
    )
    policy.grant(
        caller, owner="owner-b", scope="notes", actions={"open", "mutate_memory"},
    )
    context = policy.authorize(
        caller, owner="owner-b", scope="notes", action="open", principal="property")
    handle = CastellanHandle(replace(context, version="0.1"), policy, Store())
    with pytest.raises(AccessDenied):
        await mutate_memory(
            handle, caller, action="remove", target="note-1", content="",
            admitted=False)
