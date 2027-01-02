"""One bounded, context-carrying async runtime per provider, never a thread per call."""
from __future__ import annotations

import asyncio
import contextvars
import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable

import castellan_mem as core


class Bridge:
    MAX_INFLIGHT = 16
    MAX_STUCK = 4
    STALL_SECONDS = 30.0

    def __init__(self, open_kwargs: dict[str, Any], report: Callable[[str, Any], None]):
        from agent.memory_provider import spawn_context_thread

        self._open_kwargs = open_kwargs
        self._report = report
        self._queue: queue.Queue = queue.Queue(maxsize=self.MAX_INFLIGHT)
        self._lock = threading.Lock()
        self._pending: dict[Future, float] = {}
        self._closing = threading.Event()
        self._dropped = False
        self.ready: Future = Future()
        self.done: Future = Future()
        self._thread = spawn_context_thread(self._run, name="castellan-hermes", daemon=True)
        self._thread.start()

    def submit(self, operation: str, **kwargs: Any) -> Future:
        future: Future = Future()
        with self._lock:
            stuck = sum(time.monotonic() - started > self.STALL_SECONDS
                        for started in self._pending.values())
            self._dropped = self._dropped or stuck >= self.MAX_STUCK
            if self._closing.is_set() or self._dropped:
                raise RuntimeError("adapter runtime closed or dropped after stalled calls")
            if len(self._pending) >= self.MAX_INFLIGHT:
                raise RuntimeError("adapter in-flight limit reached")
            self._pending[future] = time.monotonic()
            self._queue.put_nowait((future, contextvars.copy_context(), operation, kwargs))
        return future

    async def _serve(self) -> None:
        try:
            async with core.open_castellan(**self._open_kwargs) as handle:
                self.ready.set_result(None)
                try:
                    while not self._closing.is_set() or not self._queue.empty():
                        try:
                            future, context, operation, kwargs = self._queue.get_nowait()
                        except queue.Empty:
                            await asyncio.sleep(0.01)
                            continue
                        try:
                            if future.set_running_or_notify_cancel():
                                # Only adapter-owned operation names reach this internal dispatcher.
                                call = getattr(core, operation)(handle, self._open_kwargs["caller"], **kwargs)
                                task = asyncio.create_task(call, context=context)
                                result = await task
                                self._report(operation, result)
                                future.set_result(result)
                        except Exception as exc:
                            self._report(operation, {"status": "error", "code": type(exc).__name__})
                            future.set_exception(exc)
                        finally:
                            with self._lock:
                                self._pending.pop(future, None)
                            self._queue.task_done()
                finally:
                    # Flush is a capture barrier, NOT a claim that extraction is complete.
                    try:
                        result = await core.flush(handle, self._open_kwargs["caller"], timeout_ms=3000)
                        self._report("flush", result)
                    finally:
                        self._report("lifecycle", {"status": "closing"})
            self.done.set_result(None)
        except BaseException as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
            if not self.done.done():
                self.done.set_exception(exc)
            self._report("lifecycle", {"status": "error", "code": type(exc).__name__})
        finally:
            self._closing.set()
            with self._lock:
                for future in self._pending:
                    if not future.done():
                        future.set_exception(RuntimeError("adapter runtime stopped; admission unconfirmed"))
                self._pending.clear()

    def _run(self) -> None:
        asyncio.run(self._serve())

    def close(self, timeout: float = 5.0) -> None:
        self._closing.set()
        self.done.result(timeout=timeout)
        self._thread.join(timeout=0.1)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()
