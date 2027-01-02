# Hermes adapter jobs 2–4 candidate and disposable proof

Scope: [#353 stage brief](https://github.com/rubyrayjuntos/castellan-mem/issues/353#issuecomment-8297537035)
and its working defaults. Trace: V1 → K3 knowledge continuity → Core and local
service → CASTELLAN-INTERFACES / BETA-04. No release criterion is marked Met.
Independent acceptance, common-installer wiring (job 5 / #383), historical
migration (#389), release publication and the live provider switch are not
claimed by this build. Bonbon reviews; Ray retains the acceptance/cutover decision.

## Publication preflight

Started clean on main = origin/main `9ad2e63d2e373669ae977b2bf4b589849bba208c`.
The checked-out AGENTS.md Bot identity rule permits signed owner-account PRs.
Authenticated repo API reported push permission; branch push dry-run and PR API
access succeeded. Recorded on [#353](https://github.com/rubyrayjuntos/castellan-mem/issues/353#issuecomment-8297826757).

## Artifact and boundary

New distribution `castellan-hermes==1.9.0`, namespace `castellan_hermes`, staged
outside the checkout by `packaging/build_hermes.py`. It depends on the exact
`castellan-mem==1.9.0` wheel, not on the legacy `hermes-librarian` distribution.
The existing root package and `src/castellan_mem` remain untouched.
The only core import is the public `castellan_mem` namespace. The adapter contains
no database driver, SQL, DSN parser, embedding implementation, ranking or renderer.
The proof observer, outside the adapter, counts rows on its own disposable database.

A new provider is created per registration/load. `initialize` binds an explicit
absolute `hermes_home`; all profile paths, credentials, authority, session, queue
and tool budget are instance-owned. A provider cannot rebind to another profile.
A trusted supplied policy/Subject pair is forwarded unchanged, without widening
its grants. Otherwise trusted host identity mints the limited ordinary grants.
Note removal gets its own `remove_memory` grant by default. Neither history
deletion nor maintenance gets a grant or a tool.

The synchronous host bridge owns one context-carrying daemon thread and one
async core context. Admission is bounded at 16 outstanding calls; four calls
stalled for 30 seconds drop admission. Host `_owner_allows` / caller-scope and
host stuck-call gates remain authoritative; the adapter also checks direct entry
points and bounds its own outstanding work. Host write callbacks only queue work;
last_status distinguishes queued/unconfirmed from core admission and completion.
Refusals, timeouts, incomplete operations and errors also log safe status/code
warnings, never raw driver messages, recalled text or credentials.
Shutdown flushes, then exits the public core context; session end calls public
`end_session` without closing it. Session switches never re-ingest copied history.

Prefetch waits at most 250 ms, retains an exact query/session future across a cold
model timeout, and uses the same public API for background queueing. Completed failed futures
are discarded so later requests can recover rather than replay a stale error. It never
creates a competing retrieval engine. A cold first request can return no evidence
with an explicit timeout; subsequent matching calls consume the completed result.
Only the core renderer's outer whitespace envelope is stripped (Hermes itself does
that); evidence/pointer bytes inside the block are unchanged. Every delivered
block is checked against `MEMORY_CONTEXT_MAX_CHARS == 6000` and
`assert len(sanitize_memory_context(rendered)) == len(rendered)`. Unsafe or
oversized output is refused, not silently truncated or re-rendered. Ingress uses
the host's recursive provider scrub before queuing any turn or note metadata.

## Configuration and development installation

Profile-owned `castellan.yaml` accepts `owner`, `scope`, `remove_memory` (true),
`tiered_injection_enabled` (true), and nonsecret public `CastellanConfig` fields
under `core`. Credentials resolve only from that profile's `.env`, without
ambient fallback/interpolation. No credential is printed. The legacy
`hermes_librarian.tiered_injection` / `hybrid_age.tiered_injection` setting is the
tool-exposure fallback. Core nondefault retrieval settings remain a known gap.
Both tools keep a shared five-call per-turn quota and preserve the core JSON
payload, provenance and pagination. Tool arguments cannot change owner or session.

Adapter-owned install/remove actions preserve the previous provider and unrelated
configuration, install one registration shim, refuse unmanaged/modified shims and
symlink escapes, and restore only the adapter-owned selection on removal. A later
owner-selected provider is not overwritten. The temporary development driver
requires this proof's disposable sandbox marker/profile and refuses reserved
ports; it is not a second product installer. Job 5 replaces it with the common
front door. No user-facing installation instructions or live changes are included.

## Explicit support matrix

| Host | Scope of proof | Runtime disposition |
|---|---|---|
| Published `hermes-agent==0.19.0`, Python 3.12 | Existing complete ABC hook map plus new no-core-open availability refusal test | Not a supported safe runtime: lacks modern caller-scope, recursive redaction, context threads, RecallStatus and 6000-character sanitizer contracts. Fails closed; no safety shims. |
| Official Hermes `v1.1.2` tag, commit `d8778557d325ba4ad5c7da02ec9717c7e7b72e66`, Python 3.12 | Real host source installed by its documented development install; adapter/core installed from real wheels | Runtime parity and disposable end-to-end proof are recorded below. Tag package metadata still says `1.0.6`; do not confuse metadata with the release tag. |
| Running live host | None | Not connected, reconfigured, restarted or switched. |

Modern Hermes deliberately refuses wheel/sdist builds; its pinned source checkout
is development-installed in the isolated environment. Neither core nor adapter
uses an editable-source bypass. Python 3.12 host import dependencies are explicitly
installed because this host tag guards its declared runtime dependencies to 3.14.
The tested matrix is not a general claim for every host/Python/dependency version.

## Hook parity evidence

`tests/test_castellan_hermes.py` uses the real v1.1.2 host and public-core doubles
for deterministic translation, failures and concurrency. Real persistence and
embeddings are separately required below; doubles alone are not acceptance.

| #423 map function | Test / check |
|---|---|
| name, is_available, initialize, shutdown | test_name_is_available_initialize_shutdown; real install/talk/restart/uninstall |
| system_prompt_block | test_register_is_fresh_and_system_block_is_static |
| prefetch, queue_prefetch | test_prefetch_queue_recall_status_and_cap; test_cold_prefetch_reuses_future_without_blocking_host; sanitizer Hypothesis invariant |
| sync_turn | test_sync_turn_ingress_owner_and_session_switch; test_recursive_redaction_before_storage; real chat row counts |
| get_tool_schemas, handle_tool_call | test_get_tool_schemas_handle_tool_call_budget_and_tiered_setting; real search/get |
| on_turn_start | shared tool quota reset in test_get_tool_schemas_handle_tool_call_budget_and_tiered_setting |
| on_session_end | barrier exercised in session/write/mutation tests; real session-end row counts |
| on_session_switch | test_sync_turn_ingress_owner_and_session_switch; real session switch |
| on_pre_compress, on_delegation | test_on_pre_compress_on_delegation_and_profile_hooks (explicit unsupported outcomes, no fabricated durability) |
| on_memory_write | test_on_memory_write_removal_permission_and_maintenance; test_owner_can_disable_note_removal; real named-note add/replace/remove |
| get_config_schema, save_config, backup_paths | test_get_config_schema_save_config_backup_paths; install/config property tests |

Additional newer-host optional hooks have explicit empty/no-op behavior: profile
creation/rename own no external resources; bind_store cannot inject private core
recents; identity_signature has no additional mapping; read/write_config_fields
use the same validated profile configuration. RecallStatus is last-prefetch-only.
Cross-profile/non-primary calls and foreign tool bindings are refused.
Concurrency admission has a controlled-clock test rather than intentionally
hanging real database threads. Unknown configuration fields have a Hypothesis
property test. Reserved-port and symlink guards have negative tests.

## Real installed proof and logs

The reproducible maintainer harness is `scripts/prove_hermes_adapter.py`. It builds
both wheels outside the checkout, copies only the cached public nomic model,
uses offline CPU fastembed, creates a fresh random-loopback Docker database,
uses the installed core's db create/upgrade/check commands, and uses real host
plugin discovery plus MemoryManager/AIAgent. A deterministic local HTTP model
answers the benign scripted conversation; no paid/external completion is used.
Separate host processes prove restart recall, both tools, note mutations, session
end/switch, same-version wheel reinstall and provider restoration. This does not
claim historical migration coverage or human level-6 acceptance.

The initial installed run passed all stages: two conversation rows, both embedded;
notes 0 → 2 → 2 after replace → 1 after named removal, with the other note still
retrievable. Owner-disabled removal left rows unchanged. History deletion and
maintenance were refused. Session end/switch and same-version wheel reinstall
left two conversation rows and one note; duplicate groups stayed zero. The prior
`builtin` provider was restored and the shim removed. Container, volume and image
were independently confirmed absent after cleanup. The 1,875-file fingerprint
was unchanged (`4b2c27d937de896a02b5d63f5c852e9193308c90e6b04fb35230cf9a4eda793d`).

The PR carries the final clean committed-candidate rerun, source SHA and wheel
hashes, alongside exact-head CI. The harness refuses a dirty checkout or a
mismatched explicit candidate SHA. Validation logs include 40 focused parity /
install / safety tests and three 0.19.0 contract/refusal tests. Removing outer
whitespace normalization in a disposable source copy makes the rendered-evidence
invariant test fail; the unmodified candidate passes. Removing reserved-port
protection likewise causes three negative tests to fail. These RED mutations
never modify the working tree. Full CI is required before handoff. Unrelated-profile fingerprints cover
nonsecret stable config/plugin/memory surfaces, excluding credentials, symlink
traversal and concurrently changing runtime/session files; they are not an
assertion that the running host's logs stayed frozen.

## Three core gaps remain Ray's acceptance decisions

1. Queued extraction has no public worker starter. Turns persist and embed, but
   this adapter cannot promise queued fact-extraction completion.
2. Public prefetch receives no recent topics/turns. Follow-up recall retains the
   core's cold-session behavior, not the legacy provider's topic enrichment.
3. Nondefault retrieval/ingestion/stewardship settings use private types. The
   adapter uses public defaults and does not import those types or fake support.
   In particular tiered-off disables tools but cannot change private core rendering.

No adapter workaround fixes these gaps. No new benchmark score, beta acceptance,
full erasure guarantee, production readiness or live switch is claimed.
