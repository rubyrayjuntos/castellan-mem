"""Direct tests for the shared WriteEngine drain boundary (#387)."""
from __future__ import annotations

import asyncio

import pytest

from castellan_mem._ingest import WriteEngine


class _Embedder:
    async def embed_text(self, content: str):
        return None


class _Store:
    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.gate = gate
        self.writes: list[tuple[str, str]] = []

    async def upsert_memory_entry(
        self, owner: str, target: str, content: str, vector, metadata
    ) -> None:
        if self.gate is not None:
            await self.gate.wait()
        self.writes.append((target, content))



def _item(session_id: str, target: str, content: str) -> dict:
    return {
        "type": "memory",
        "agent_identity": "owner-a",
        "session_id": session_id,
        "action": "add",
        "target": target,
        "content": content,
        "metadata": {},
    }


@pytest.mark.asyncio
async def test_drain_joins_real_admitted_write_and_worker_stays_alive() -> None:
    store = _Store()
    engine = WriteEngine(store, _Embedder(), "owner-a")
    try:
        first = await engine.enqueue(_item("session-a", "note-a", "first"))
        assert first.status == "admitted"
        drained = await engine.drain(1.0)
        assert drained.joined and drained.pending == 0
        assert store.writes == [("note-a", "first")]

        second = await engine.enqueue(_item("session-b", "note-b", "second"))
        assert second.status == "admitted"
        drained_again = await engine.drain(1.0)
        assert drained_again.joined and drained_again.pending == 0
        assert store.writes == [("note-a", "first"), ("note-b", "second")]
    finally:
        await engine.stop(1.0)


@pytest.mark.asyncio
async def test_drain_reports_timeout_and_pending_work_without_stopping_worker() -> None:
    gate = asyncio.Event()
    store = _Store(gate)
    engine = WriteEngine(store, _Embedder(), "owner-a")
    try:
        admitted = await engine.enqueue(_item("session-a", "note-a", "blocked"))
        assert admitted.status == "admitted"
        timed_out = await engine.drain(0.01)
        assert not timed_out.joined
        assert timed_out.pending == 1

        gate.set()
        completed = await engine.drain(1.0)
        assert completed.joined and completed.pending == 0
        assert store.writes == [("note-a", "blocked")]
    finally:
        gate.set()
        await engine.stop(1.0)
