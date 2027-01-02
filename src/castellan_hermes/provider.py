"""Thin Hermes MemoryProvider translation over the public castellan_mem API.

Known core gaps are deliberately not repaired here: no public extraction-worker
starter, prefetch uses empty recent topics/turns, and non-default retrieval/ingest
settings have no public types. queue_prefetch schedules the SAME public prefetch
on our host bridge (not a core queue or a second retrieval engine); only an exact
query/session match may consume it. Checkpoint and delegation ingestion are not
claimed. No maintenance/history-deletion grants are minted.
"""
from __future__ import annotations

import copy
import json
import logging
import threading
from concurrent.futures import Future, TimeoutError
from pathlib import Path
from typing import Any

from agent.memory_provider import MemoryProvider

import castellan_mem as core

from .bridge import Bridge
from .config import ADAPTER_KEYS, core_config, load, profile_home, read_document, validate


class CastellanMemoryProvider(MemoryProvider):
    """One instance per Hermes load, bound permanently to one explicit profile."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bridge: Bridge | None = None
        self._home: Path | None = None
        self._settings = None
        self._bound: dict[str, Any] | None = None
        self._session_id = ""
        self._identity = "default"
        self._context = "primary"
        self._recall = None
        self._queued: tuple[str, str, Future] | None = None
        self._tool_calls = 0
        self._reason = ""
        self._status: dict[str, Any] = {}
        self._host_context: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "castellan"

    def is_available(self) -> bool:
        try:
            # These host contracts are mandatory; missing safety machinery fails closed.
            from agent.context_engine.contract import sanitize_memory_context
            from agent.memory_caller_scope import bound_scope, caller_scope
            from agent.memory_manager import _redact_for_provider
            if self._home is not None:
                load(self._home, self._identity)
            self._reason = ""
            return bool(core.SUPPORTED_VERSIONS and caller_scope and bound_scope
                        and _redact_for_provider and sanitize_memory_context)
        except Exception:
            self._reason = "Required Hermes safety contracts or profile configuration unavailable"
            return False

    def unavailable_reason(self) -> str:
        return self._reason

    @property
    def last_status(self) -> dict[str, Any]:
        """Safe operation outcomes/receipts, never exception messages or credentials."""
        with self._lock:
            return dict(self._status)

    def _report(self, operation: str, result: Any) -> None:
        value = result.to_dict() if hasattr(result, "to_dict") else result
        # Do not keep recalled text in a status/diagnostic surface.
        if operation == "prefetch":
            value = result if isinstance(result, dict) else {
                "status": getattr(result, "status", "error"),
                "code": getattr(result, "code", None)}
        elif operation in {"get_memory", "search_memory"}:
            value = {"status": "returned"}
        with self._lock:
            self._status[operation] = value
        if isinstance(value, dict) and value.get("status") in {"error", "timeout", "refused", "incomplete"}:
            logging.getLogger(__name__).warning(
                "Castellan %s status=%s code=%s", operation,
                value["status"], value.get("code", value.get("reason", "unavailable")))

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        """Bind hermes_home; optional config=CastellanConfig, policy=AuthorityPolicy,
        caller=Subject for explicit embedding/proof. A supplied policy/caller pair
        is propagated unchanged and NEVER auto-granted. owner/scope are trusted
        initialize-time bindings, never tool arguments.
        """
        from agent.memory_caller_scope import bound_scope

        home = profile_home(kwargs.get("hermes_home", ""))
        if self._home is not None and home != self._home:
            raise ValueError("a provider instance cannot be rebound to another profile")
        if self._bridge is not None:
            self.shutdown()
            if self._bridge is not None and self._bridge.alive:
                raise RuntimeError("previous runtime still closing; use a new instance")
        identity = kwargs.get("agent_identity") or "default"
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("agent_identity must be nonblank")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be nonblank")
        settings, options = load(home, identity)
        config = kwargs.get("config")
        if config is None:
            config = core_config(home, options)
        if not isinstance(config, core.CastellanConfig):
            raise ValueError("config must be a public CastellanConfig")
        if config.port in {5450, 5452, 5461}:
            raise ValueError("reserved database port refused")
        owner, scope = kwargs.get("owner", settings.owner), kwargs.get("scope", settings.scope)
        policy, caller = kwargs.get("policy"), kwargs.get("caller")
        if (policy is None) != (caller is None):
            raise ValueError("policy and caller must be supplied together")
        if policy is None:
            policy = core.AuthorityPolicy()
            caller = policy.issue_subject(identity)
            actions = {"open", "prefetch", "record_turn", "end_session", "flush", "mutate_memory",
                       "get_memory", "search_memory"}
            if settings.remove_memory:
                actions.add("remove_memory")
            policy.grant(caller, owner=owner, scope=scope, actions=actions)
        if not isinstance(policy, core.AuthorityPolicy) or not isinstance(caller, core.Subject):
            raise ValueError("policy/caller must use public authority types")
        self._home, self._settings, self._identity = home, settings, identity
        self._bound = bound_scope(str(home), identity)
        self._session_id = session_id
        self._context = kwargs.get("agent_context") or "primary"
        self._host_context = {k: kwargs.get(k) for k in (
            "agent_context", "user_id", "user_id_alt", "parent_session_id", "platform", "agent_workspace")}
        self._queued, self._recall, self._tool_calls = None, None, 0
        self._bridge = Bridge({"config": config, "policy": policy, "caller": caller,
                               "version": core.SUPPORTED_VERSIONS[0], "principal": identity,
                               "owner": owner, "scope": scope}, self._report)
        try:
            self._bridge.ready.result(timeout=min(config.open_timeout_s + 2.0, 15.0))
        except Exception:
            self._report("initialize", {"status": "error", "code": "open_failed"})
            self.shutdown()
            raise RuntimeError("Castellan initialization failed; check configuration and core readiness") from None

    def _allows(self, hook: str, kwargs: dict[str, Any] | None = None, *, write: bool = False) -> bool:
        # _owner_allows belongs to MemoryManager; never call it on a provider.
        # Repeat its underlying host scope check for direct provider entry points.
        from agent.memory_caller_scope import caller_scope

        supplied = kwargs or {}
        ok = self._bridge is not None and self._bound is not None
        if ok and supplied.get("hermes_home") is not None:
            ok = profile_home(supplied["hermes_home"]) == self._home
        if ok and supplied.get("agent_identity") is not None:
            ok = supplied["agent_identity"] == self._identity
        if ok:
            ok = caller_scope(self._bound, f"castellan {hook}") is not None
        if self._context != "primary":
            ok = False
        if not ok:
            self._report(hook, {"status": "refused", "code": "caller_scope"})
        return bool(ok)

    @staticmethod
    def _redact(*values: Any, urls: bool = True) -> Any:
        # Use the host's recursive, learned-token scrub, including transcript/tool content.
        from agent.memory_manager import _redact_for_provider
        return copy.deepcopy(_redact_for_provider(*values, urls=urls))

    def _session(self, session_id: str = "") -> str:
        with self._lock:
            if session_id and session_id != self._session_id:
                raise ValueError("session does not match the current binding")
            return self._session_id

    def _submit(self, operation: str, **kwargs: Any) -> Future:
        if self._bridge is None:
            raise RuntimeError("provider not initialized")
        return self._bridge.submit(operation, **kwargs)

    def system_prompt_block(self) -> str:
        return ""

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self._recall = None
        if not self._allows("prefetch"):
            return ""
        future: Future | None = None
        try:
            session = self._session(session_id)
            query = self._redact(query)
            if not isinstance(query, str) or not query.strip():
                return ""
            with self._lock:
                queued = self._queued
                if queued is not None and queued[:2] == (session, query):
                    future = queued[2]
                else:
                    future = self._submit("prefetch", query=query)
                    self._queued = (session, query, future)
            result = future.result(timeout=0.25)
            if result.status != "ok":
                return ""
            # The host sanitizer strips outer envelope whitespace. Core renderers
            # intentionally end in a newline; normalize only that host envelope,
            # leaving every evidence/pointer byte inside it untouched.
            rendered = result.rendered_evidence.strip()
            from agent.context_engine.contract import (
                MEMORY_CONTEXT_MAX_CHARS,
                sanitize_memory_context,
            )
            sanitized = sanitize_memory_context(rendered)
            if len(rendered) > min(MEMORY_CONTEXT_MAX_CHARS, 6000) or len(sanitized) != len(rendered):
                self._report("prefetch", {"status": "refused", "code": "unsafe_rendering"})
                return ""
            assert len(sanitize_memory_context(rendered)) == len(rendered)
            if rendered:
                from agent.memory_provider import RecallStatus
                self._recall = RecallStatus(provider_label="Castellan", count=result.recall_count)
            return sanitized
        except TimeoutError:
            self._report("prefetch", {"status": "timeout", "code": "host_deadline"})
        except Exception as exc:
            self._report("prefetch", {"status": "error", "code": type(exc).__name__})
        finally:
            if future is not None and future.done():
                with self._lock:
                    if self._queued is not None and self._queued[2] is future:
                        self._queued = None
        return ""

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        """Host-only scheduling of public prefetch; no core queue equivalence claimed."""
        if not self._allows("queue_prefetch"):
            return
        try:
            session, query = self._session(session_id), self._redact(query)
            if not query or not query.strip():
                return
            with self._lock:
                if self._queued and not self._queued[2].done():
                    self._report("queue_prefetch", {"status": "skipped", "code": "already_pending"})
                    return
                self._queued = (session, query, self._submit("prefetch", query=query))
        except Exception as exc:
            self._report("queue_prefetch", {"status": "error", "code": type(exc).__name__})

    def recall_status(self) -> Any:
        return self._recall

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "",
                  messages: list[dict[str, Any]] | None = None, turn_author: dict[str, Any] | None = None) -> None:
        if not self._allows("sync_turn", write=True):
            return
        try:
            session = self._session(session_id)
            user, assistant, messages = self._redact(user_content, assistant_content, messages)
            self._submit("record_turn", session_id=session, user_content=user,
                         assistant_content=assistant, messages=messages, admitted=True)
            self._report("sync_turn", {"status": "queued", "durable": False})
        except Exception as exc:
            self._report("sync_turn", {"status": "error", "code": type(exc).__name__})

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        if self._settings is not None and not self._settings.tiered_injection_enabled:
            return []
        return [
            {"name": "memory_get", "description": "Fetch your own source-qualified memory refs; use next_offset to continue.",
             "parameters": {"type": "object", "properties": {
                 "ids": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                 "offset": {"type": "integer", "minimum": 0}}, "required": ["ids"], "additionalProperties": False}},
            {"name": "memory_search", "description": "Search your own memory beyond current context.",
             "parameters": {"type": "object", "properties": {
                 "query": {"type": "string"}, "k": {"type": "integer", "minimum": 1, "maximum": 10}},
                 "required": ["query"], "additionalProperties": False}},
        ]

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> str:
        def error(code: str) -> str:
            return json.dumps({"status": "refused", "error": code})
        if not self._allows("handle_tool_call", kwargs):
            return error("caller_scope")
        if not self._settings.tiered_injection_enabled:
            return error("tools_disabled")
        if tool_name not in {"memory_get", "memory_search"}:
            return error("unsupported_tool")
        try:
            with self._lock:
                if self._tool_calls >= 5:
                    return error("tool_budget_exceeded")
                self._tool_calls += 1
            args = self._redact(args, urls=False)
            if not isinstance(args, dict):
                return error("invalid_arguments")
            if tool_name == "memory_get":
                if set(args) - {"ids", "offset"}:
                    return error("invalid_arguments")
                ids, offset = args.get("ids"), args.get("offset", 0)
                if not isinstance(ids, list) or not 1 <= len(ids) <= 10 or not all(isinstance(i, str) for i in ids):
                    return error("invalid_ids")
                if type(offset) is not int or offset < 0:
                    return error("invalid_offset")
                future = self._submit("get_memory", ids=ids, offset=offset)
            else:
                if set(args) - {"query", "k"}:
                    return error("invalid_arguments")
                query, k = args.get("query"), args.get("k", 5)
                if not isinstance(query, str) or not query.strip() or type(k) is not int or not 1 <= k <= 10:
                    return error("invalid_query_or_k")
                future = self._submit("search_memory", query=query, k=k)
            result = future.result(timeout=3.0)
            # Payload is the legacy JSON object: preserve bodies, provenance and pagination.
            return json.dumps(result.payload if hasattr(result, "payload") else result.to_dict(), ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"status": "error", "error": type(exc).__name__})

    def on_turn_start(self, turn_number: int, message: str, **kwargs: Any) -> None:
        if self._allows("on_turn_start", kwargs):
            with self._lock:
                self._tool_calls = 0

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        if not self._allows("on_session_end", write=True):
            return
        try:
            result = self._submit("end_session", session_id=self._session(), timeout_ms=3000).result(timeout=4.0)
            self._report("end_session", result)
        except Exception as exc:
            self._report("end_session", {"status": "incomplete", "code": type(exc).__name__})

    def on_session_switch(self, new_session_id: str, *, parent_session_id: str = "", reset: bool = False,
                          rewound: bool = False, **kwargs: Any) -> None:
        if not self._allows("on_session_switch", kwargs) or not isinstance(new_session_id, str) or not new_session_id.strip():
            return
        # Core operations carry explicit session labels: queued work keeps its captured old id.
        # Rewind is NOT authorization to erase history. No copied transcript is re-ingested.
        with self._lock:
            self._session_id = new_session_id
            self._queued, self._recall, self._tool_calls = None, None, 0
            self._host_context.update(parent_session_id=parent_session_id, reset=reset, rewound=rewound)

    def on_pre_compress(self, messages: list[dict[str, Any]], *, require_checkpoint: bool = False) -> str:
        self._report("on_pre_compress", {"status": "unsupported", "code": "no_public_checkpoint"})
        if require_checkpoint:
            raise RuntimeError("Castellan has no public checkpoint operation")
        return ""

    def on_delegation(self, task: str, result: str, *, child_session_id: str = "", **kwargs: Any) -> None:
        self._report("on_delegation", {"status": "unsupported", "code": "no_public_delegation_event"})

    def on_memory_write(self, action: str, target: str, content: str, metadata: dict[str, Any] | None = None) -> None:
        if not self._allows("on_memory_write", write=True):
            return
        if action not in {"add", "replace", "remove"} or target not in {"memory", "user"}:
            self._report("mutate_memory", {"status": "refused", "code": "unsupported_mutation"})
            return
        if action == "remove" and not self._settings.remove_memory:
            self._report("mutate_memory", {"status": "refused", "code": "remove_memory_disabled"})
            return
        try:
            session = self._session()
            content, metadata = self._redact(content, dict(metadata or {}))
            # Newer Hermes identifies the locked native entry with previous_content;
            # the public core's replace contract names that selector old_text.
            if action == "replace" and metadata.get("previous_content"):
                metadata["old_text"] = metadata["previous_content"]
            if metadata.get("session_id") not in {None, "", session}:
                raise ValueError("mutation session mismatch")
            self._submit("mutate_memory", action=action, target=target, content=content,
                         metadata=metadata, session_id=session, admitted=True)
            self._report("on_memory_write", {"status": "queued", "durable": False})
        except Exception as exc:
            self._report("mutate_memory", {"status": "error", "code": type(exc).__name__})

    def shutdown(self) -> None:
        bridge = self._bridge
        if bridge is None:
            return
        try:
            bridge.close(timeout=5.0)
            self._report("shutdown", {"status": "closed"})
        except Exception as exc:
            self._report("shutdown", {"status": "incomplete", "code": type(exc).__name__})
        finally:
            self._queued, self._recall = None, None
            if not bridge.alive:
                self._bridge = None

    def get_config_schema(self) -> list[dict[str, Any]]:
        return [
            {"key": "owner", "description": "Core owner (defaults to agent_identity)", "type": "text"},
            {"key": "scope", "description": "Core authority scope", "type": "text", "default": "memory"},
            {"key": "tiered_injection_enabled", "description": "Expose memory_get/search; legacy tiered_injection fallback", "type": "boolean", "default": True},
            {"key": "remove_memory", "description": "Permit removal of the named note only", "type": "boolean", "default": True},
        ]

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        import os
        import tempfile

        import yaml

        home = profile_home(hermes_home)
        if set(values) - ADAPTER_KEYS:
            raise ValueError("unsupported adapter settings")
        path = home / "castellan.yaml"
        previous = read_document(path)
        merged = dict(previous)
        for key, value in values.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        # Unknown existing user keys are preserved; unknown submitted keys are refused.
        validate({k: v for k, v in merged.items() if k in ADAPTER_KEYS})
        home.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".castellan-", dir=home)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                yaml.safe_dump(merged, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def backup_paths(self) -> list[str]:
        # castellan.yaml/.env live INSIDE HERMES_HOME: the host already backs them up.
        # The host contract asks only for external state; the adapter owns none.
        return []

    def identity_signature(self) -> dict[str, Any]:
        return {}

    def bind_store(self, store: Any) -> None:
        # Public prefetch cannot accept session recents yet. Do not bolt on a second retriever.
        pass

    def read_config_fields(self, hermes_home: str) -> dict[str, Any]:
        values = read_document(profile_home(hermes_home) / "castellan.yaml")
        return {"values": {k: v for k, v in values.items() if k in ADAPTER_KEYS}, "placeholders": {}}

    def write_config_fields(self, values: dict[str, Any], hermes_home: str) -> None:
        self.save_config(values, hermes_home)

    def on_profile_created(self, profile_name: str, hermes_home: str) -> None:
        pass

    def on_profile_renamed(self, old_name: str, new_name: str, hermes_home: str) -> None:
        pass
