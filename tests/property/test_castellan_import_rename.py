"""Compatibility proof for the v1.9.0-to-castellan_mem namespace move.

The frozen derivation is taken from v1.9.0 commit 9a29df58.
"""
from __future__ import annotations

import hashlib

from hypothesis import given, settings
from hypothesis import strategies as st

from castellan_mem import receipt_for, ref_for


@settings(max_examples=200, deadline=None)
@given(
    st.text(min_size=1, max_size=40),
    st.text(min_size=1, max_size=40),
    st.text(min_size=1, max_size=40),
)
def test_receipts_and_refs_match_v1_9_frozen_derivation(owner, scope, key) -> None:
    """The renamed import preserves the v1.9.0 deterministic identifiers."""
    def frozen(kind: str) -> str:
        digest = hashlib.sha256(
            "\0".join((kind, owner, scope, key)).encode("utf-8")
        )
        return f"{kind}_{digest.hexdigest()[:32]}"

    assert receipt_for(owner, scope, key) == frozen("rcpt")
    assert ref_for(owner, scope, key) == frozen("ref")
