---
spec_id: CASTELLAN-HERMES-HOOKS
title: Castellan to Hermes MemoryProvider hook map
status: proposed
vision_outcome: V1
primary_kpi: K3 · Knowledge continuity
roadmap_objective: Core and local service
issues: [353, 423]
release_rows: [BETA-04]
supersedes: []
superseded_by:
---

# CASTELLAN-HERMES-HOOKS — Castellan to Hermes MemoryProvider hook map

**Status:** adapter implementation on the #353 jobs 2–4 candidate; independent acceptance and live cutover remain separate
**Hermes contract:** `hermes-agent==0.19.0` (the CI contract)
**Related:** #353, #382, #387, #383, #423

This document is the implementation boundary for the Hermes adapter. Every public
method on Hermes Agent 0.19.0's `MemoryProvider` is listed exactly once. The
adapter translates host lifecycle and tool events to Castellan's public API; it
must not open a database, parse a DSN, duplicate retrieval or extraction logic,
or silently invent a workaround for a missing core operation.

The live Hermes installation is a separate compatibility target. It currently
is declared as v1.1.2 by the stage brief and has additional provider methods; those
are not silently folded into the 0.19.0 contract. The isolated runtime proof uses
the official v1.1.2 tag at `d8778557d325ba4ad5c7da02ec9717c7e7b72e66`.
Its Python distribution metadata still says 1.0.6, so the tag and commit identify
the runtime, not that metadata alone. Published 0.19.0 is the ABC/map CI target;
the adapter fails closed there because caller-scope/redaction/sanitizer safety
contracts are absent. See the [candidate report](../../reports/353-hermes-adapter-build.md).

## Identity and lifecycle

| Hermes method | Adapter action | Castellan public call / boundary | Identity and session | Error, refusal and repeat semantics |
|---|---|---|---|---|
| `name` | Return the adapter provider id chosen by the package/install contract. | None. | Provider id is host-facing; it must not rename Castellan core data. | Stable across install and upgrade; aliases remain only for compatibility. |
| `is_available` | Check installed core, configuration shape and local dependencies without network or database work. | None; use package/config inspection only. | Bound to the profile's `HERMES_HOME` during initialization. | False with an actionable reason; never make availability depend on a live query. |
| `initialize(session_id, **kwargs)` | Create one provider instance binding profile, owner, caller identity, core handle and host context. | `open_castellan(...)` (or the finalized standalone equivalent). | Preserve `session_id`, `owner`, `scope`, `agent_identity`, `hermes_home`, `agent_context` and `user_id` from Hermes. | A new instance per profile; no module/class mutable profile state. Repeat initialization must close/rebind safely, not cross profiles. |
| `system_prompt_block` | Return only static adapter instructions if the final contract needs them. | None; recalled evidence uses `prefetch`, not this method. | No session-specific evidence here. | Empty string is valid; never place dynamic recall here. |
| `prefetch(query, session_id)` | Translate the sanitized host query into typed recall and return the core's rendered evidence unchanged or through the finalized safe renderer. | `prefetch(handle, caller, query=...)` → `EvidenceResult`. | Use the bound profile owner and current session id. | Empty/error/timeout returns no evidence and a status; authorization failures remain distinguishable. Must stay under Hermes's 6,000-character sanitize cap. |
| `queue_prefetch(query, session_id)` | Schedule background recall only if the core API exposes an equivalent safe queue. | No public equivalent currently proven. | Session-scoped queue; never share mutable queues between profiles. | If unsupported, record the gap; do not implement a second retrieval engine. |
| `sync_turn(user_content, assistant_content, session_id, messages)` | Translate a completed turn and enqueue/persist it through the core. | `record_turn(handle, caller, session_id=..., user_content=..., assistant_content=..., messages=...)`. | Pass profile owner, caller identity and session id; preserve the messages shape where supported. | Non-blocking host behavior with an explicit receipt/degraded status; retries must be idempotent. No silent cross-session writes. |
| `get_tool_schemas` | Expose exactly the supported memory tools, with the same tiered-injection setting as the current plugin. | None. | Schemas are profile configuration, not database access. | No core-tool name collisions; empty list only when the setting disables tools. |
| `handle_tool_call(tool_name, args, **kwargs)` | Translate `memory_search` and `memory_get` arguments to typed calls and return a JSON string. | `search_memory(...)` and `get_memory(...)`. | Use the bound owner/caller; never accept owner or DSN from tool arguments. | Unknown tool is a structured error; authorization/refusal is structured JSON; repeated calls are owner-scoped and deterministic. |
| `shutdown` | Flush this provider/session's resources and close the core handle only at host teardown. | `flush(...)` as appropriate, then the finalized core close boundary. | Must not terminate Castellan or other sessions when only one Hermes conversation ends. | Idempotent; no blocking indefinite drain; errors are logged/returned through the host contract. |

## Optional lifecycle hooks

| Hermes method | Adapter action | Castellan public call / boundary | Identity and session | Error, refusal and repeat semantics |
|---|---|---|---|---|
| `on_turn_start(turn_number, message, **kwargs)` | Update per-turn metadata/tool budget only; do not duplicate retrieval. | No public call currently proven. | Current session and caller identity from kwargs. | No-op if unsupported; must never block or mutate another session. |
| `on_session_end(messages)` | End one Hermes conversation and finish its queued work while leaving Castellan and other sessions alive. | `end_session(handle, caller, session_id, timeout_ms)`. | Exact session id must be retained from initialization/switch. | Distinct from `shutdown`; repeat is idempotent; timeout/degraded work is returned as incomplete rather than claimed complete. |
| `on_session_switch(new_session_id, parent_session_id, reset, rewound, **kwargs)` | Rebind the provider's session context without rebinding profile/core state. | Finalized session bind/switch API, or explicit no-op if core has no durable session state. | Preserve owner/profile; replace only the session binding. | Old session cannot receive new writes; `/new`, `/resume`, `/branch` and rewound histories need explicit tests. |
| `on_pre_compress(messages)` | Checkpoint or persist the current turn set before Hermes compaction if the core contract supports it. | No public checkpoint call is proven for this adapter version. | Current profile/session. | Record unsupported behavior; never claim durability without a public call and test. |
| `on_delegation(task, result, child_session_id)` | Record delegation only if Castellan has a public event/turn representation; otherwise no-op and document. | `record_turn` only if the finalized contract explicitly treats delegation as a turn. | Parent and child session identities must not be conflated. | No duplicate user/assistant turn writes; no hidden extraction path. |
| `on_memory_write(action, target, content, metadata)` | Translate explicit add/replace/remove mutations. | `mutate_memory(handle, caller, action=..., target=..., content=..., metadata=...)`. | Owner/caller from bound context; target is the named note, not a broad delete selector. | Remove only the named note; Hermes removal is enabled by default but can be refused by owner setting; repeat follows core idempotency/conflict rules. |

## Configuration, profile and maintenance hooks

| Hermes method | Adapter action | Castellan public call / boundary | Identity and session | Error, refusal and repeat semantics |
|---|---|---|---|---|
| `get_config_schema` | Publish only adapter settings that are actually supported by the standalone core and installer. | Core config schema after #382/#383 freeze. | Profile-scoped settings under the selected `HERMES_HOME`. | Do not expose settings the core cannot honor; unknown settings are not silently accepted. |
| `save_config(values, hermes_home)` | Persist adapter-owned host configuration through the installer/config contract. | Castellan setup/config boundary, not direct SQL. | Write only the supplied profile's Hermes home. | Preserve unrelated user keys; validate values; repeated save is deterministic. |
| `backup_paths` | Declare files the installer must preserve before upgrade/uninstall. | None. | Profile-specific paths only. | Missing optional files are reported, not fabricated; backups must support rollback. |

## Commands and installer scope

The adapter does not own a second product CLI. The common Castellan installer
(#383) selects the interface and invokes adapter-owned Hermes install, upgrade and
uninstall actions. Every current command in `pyproject.toml` must be mapped by
#423 to a replacement or an explicit owner decision; this document does not invent
command names. The adapter must preserve legacy `hybrid-age` installs through the
migration contract in #389 and restore a user's prior provider on uninstall.

## Gaps that block parity claims

- `queue_prefetch` has no proven public core queue equivalent.
- **Package boundary:** #382 landed the standalone `castellan-mem` / `castellan_mem` wheel. This candidate adds the separate optional `castellan-hermes` / `castellan_hermes` distribution, staged by `packaging/build_hermes.py`; neither core nor legacy plugin is changed.
- **Session end:** #387's `end_session` contract is implemented on this branch with a shared-queue drain, optional extraction flush, explicit permission, and incomplete-on-timeout result. Integration and cross-path parity proof remain outstanding.
- Follow-up topic/session context and non-default settings remain decisions in #353.
- Hermes 0.19.0 remains the ABC/map CI reference, not a supported safe runtime; isolated v1.1.2-tag runtime proof is separate.
- New package path is `src/castellan_hermes`, per the stage brief's delegated layout choice.
- `queue_prefetch` is adapter-owned bounded scheduling of the same public `prefetch`, not a new core queue or retrieval algorithm.

## Required proof

`tests/test_hermes_hook_map.py` must compare the 0.19.0 `MemoryProvider` methods
against this table, verify every named Castellan symbol exists in the public
package, and fail on missing, duplicate or extra rows. A fresh environment must
run the test against the installed `hermes-agent==0.19.0` package with no skipped
contract test. The adapter's later acceptance must add real-package install,
restart, recall, tool, session-switch, removal, provider-restore, profile-isolation
and row-count/no-duplication logs.
