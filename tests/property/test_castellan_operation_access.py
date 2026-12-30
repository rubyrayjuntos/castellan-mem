"""Generated permission-model proof for the registered operations (#421)."""
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from castellan_mem import AccessDenied, AuthorityPolicy
from castellan_mem.operations import OPERATIONS

OPERATION_CASES = st.tuples(st.sampled_from(OPERATIONS), st.booleans(), st.integers())


@settings(max_examples=200, deadline=None)
@given(OPERATION_CASES)
def test_each_operation_requires_its_own_current_permission(case) -> None:
    operation, granted, _salt = case
    policy = AuthorityPolicy()
    caller = policy.issue_subject("operation-test")
    actions = {"open"}
    if granted:
        actions.add(operation)
    policy.grant(caller, owner="owner-a", scope="scope-a", actions=actions)

    if granted:
        context = policy.authorize(
            caller, owner="owner-a", scope="scope-a", action=operation)
        assert context.action == operation
    else:
        with pytest.raises(AccessDenied):
            policy.authorize(
                caller, owner="owner-a", scope="scope-a", action=operation)


@settings(max_examples=200, deadline=None)
@given(OPERATION_CASES)
def test_revoking_an_operation_permission_blocks_the_next_call(case) -> None:
    operation, _granted, _salt = case
    policy = AuthorityPolicy()
    caller = policy.issue_subject("operation-test")
    grant_id = policy.grant(
        caller,
        owner="owner-a",
        scope="scope-a",
        actions={"open", operation},
    )
    assert policy.authorize(
        caller, owner="owner-a", scope="scope-a", action=operation).action == operation

    assert policy.revoke(grant_id)
    with pytest.raises(AccessDenied):
        policy.authorize(caller, owner="owner-a", scope="scope-a", action=operation)
