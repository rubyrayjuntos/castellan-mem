# HEAMS Stewardship Comparison Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a faithful external HEAMS plugin for Hermes Librarian and a reproducible comparison pipeline that keeps HEAMS results, Hermes log metrics and independent probes visibly separate and evidence-qualified.

**Architecture:** HEAMS discovers a separate integration package through its public plugin entry point. The plugin calls only Hermes product-facing provider operations and a new deterministic flush barrier; local reporters and probes produce independent artifacts that a schema-validated join renders without recalculating upstream scores. The implementation stops after a no-hosted-model pilot is locally reproducible; a scored comparison run requires separate cost and execution approval.

**Tech Stack:** Python 3.12 for the HEAMS integration, Python 3.11+ Hermes runtime, pytest, Hypothesis, Pydantic, asyncpg, Postgres 17 + Apache AGE + pgvector, JSON Schema, HEAMS 1.0.0 commit `c09771f7978646e90580d974e90d92574eeba66e`.

**Spec:** `docs/specs/HEAMS_STEWARDSHIP_COMPARISON.md`

## Global Constraints

- Do not modify HEAMS core, benchmark definitions, datasets, judges or rollups.
- Import HEAMS only from `heams.memory_systems.api`; Hermes runtime must not import HEAMS.
- Do not add benchmark-only deletion, recall, policy or graph powers to Hermes.
- Never place DSNs, environment values, queries, answers, owner ids, target refs, source refs, decision rows or memory text in committed artifacts.
- Every value in the comparison must carry evidence source, `n`, status and coverage/exclusions where applicable.
- `n/a` is never numeric zero; provider-log results never stand in for cross-provider probes.
- Completeness below 0.99, unknown completeness, invalid chain state, missing hooks and ISO-F3 delete windows degrade exactly as specified.
- Use a fresh loopback database whose name and `heams_benchmark_guard` marker satisfy spec §6.2.1. Never fall back to the development or installed database.
- Do not run hosted-model benchmarks or incur model spend without explicit user approval.
- Every new Markdown document includes a changelog with version, created date, modified date, author and notes.

## Review Focus

- A provider write acknowledged before it is durable: the adapter must block on the flush watermark, not sleep or poll arbitrary table counts. Covered in Task 1 and Task 2 tests.
- A plausible local DSN pointing to real data: the database guard must reject it before any provider initialization or migration. Covered in Task 2 integration tests.
- A missing/unsupported delete becoming a false pass: HEAMS must receive `skipped`, while the outside probe records unchanged recall as failure. Covered in Task 2 and Task 4 tests.
- Cross-sample aggregation that averages ratios or percentiles: the reporter must pool inputs and keep contributing-sample counts. Covered in Task 3 property tests.
- Cyclic or unstable artifact hashes: the frozen run-contract hash, final manifest and detached `SHA256SUMS` must reproduce byte-for-byte. Covered in Task 5 property tests.

---

### Task 1: Deterministic Provider and Decision-Log Flush Barrier

**Files:**
- Create: `src/hermes_librarian/flush.py`
- Modify: `src/hermes_librarian/decision_log.py`
- Modify: `src/hermes_librarian/provider.py`
- Test: `tests/test_provider_flush.py`
- Test: `tests/test_decision_log_sink.py`
- Test: `tests/integration/test_provider_flush.py`

**Interfaces:**
- Produces: `FlushResult` and `HermesLibrarianMemoryProvider.flush(timeout_s: float) -> FlushResult` for Task 2.
- Produces: `DecisionSink.aflush(timeout_s: float) -> dict[str, Any]`, which drains events submitted before the call and returns the health snapshot.
- Consumes: existing write queue, durable outbox, `DecisionSink.flush_once()` and provider event loop.

- [ ] **Step 1: Add failing unit tests for the flush result contract**

Define assertions for `FlushResult(settled, writes_pending, outbox_pending, decisions_pending, timed_out, detail)` and prove invalid/non-positive timeouts are rejected.

- [ ] **Step 2: Add failing sink tests for watermark semantics**

Test that events emitted before `aflush()` are written, an event emitted after the captured watermark is not required for that call, writer failure returns an unsettled snapshot, and the method never discards a queued event merely because the timeout expires.

- [ ] **Step 3: Implement `DecisionSink.aflush(timeout_s: float) -> dict[str, Any]`**

Use a sink-owned monotonic accepted/written watermark. Preserve fail-open behavior for ordinary hooks; the explicit benchmark barrier is allowed to report failure but must not raise through recall.

- [ ] **Step 4: Add failing provider tests for write/outbox/decision coordination**

Cover a normal write, replayed outbox row, slow drain, decision writer error and timeout. Assert that extraction jobs are outside the barrier.

- [ ] **Step 5: Implement the provider barrier**

Add `FlushResult` in `flush.py` and `flush()` in `provider.py`. Capture the caller's write/outbox/decision watermarks, wait on the provider loop, and return structured failure rather than inferred success.

- [ ] **Step 6: Add the real-Postgres integration test**

Insert a turn through the provider, call `flush()`, and assert the conversation row, settled outbox state and corresponding decision row exist before the call returns.

- [ ] **Step 7: Run Task 1 validation**

Run:

```bash
pytest -q tests/test_provider_flush.py tests/test_decision_log_sink.py
HERMES_TEST_DSN="$HERMES_TEST_DSN" pytest -q tests/integration/test_provider_flush.py
ruff check src/hermes_librarian/flush.py src/hermes_librarian/decision_log.py src/hermes_librarian/provider.py tests/test_provider_flush.py tests/test_decision_log_sink.py tests/integration/test_provider_flush.py
```

Expected: all selected tests pass; no hosted calls.

- [ ] **Step 8: Commit Task 1**

```bash
git add src/hermes_librarian/flush.py src/hermes_librarian/decision_log.py src/hermes_librarian/provider.py tests/test_provider_flush.py tests/test_decision_log_sink.py tests/integration/test_provider_flush.py
git commit -m "feat: add deterministic provider flush barrier"
```

### Task 2: External HEAMS Plugin and Isolated Lifecycle

**Files:**
- Create: `integrations/heams_memory_hermes_librarian/pyproject.toml`
- Create: `integrations/heams_memory_hermes_librarian/src/heams_memory_hermes_librarian/__init__.py`
- Create: `integrations/heams_memory_hermes_librarian/src/heams_memory_hermes_librarian/plugin.py`
- Create: `integrations/heams_memory_hermes_librarian/src/heams_memory_hermes_librarian/lifecycle.py`
- Create: `integrations/heams_memory_hermes_librarian/tests/test_plugin.py`
- Create: `integrations/heams_memory_hermes_librarian/tests/test_lifecycle.py`
- Create: `integrations/heams_memory_hermes_librarian/tests/test_postgres_lifecycle.py`

**Interfaces:**
- Consumes: `HermesLibrarianMemoryProvider.flush()` from Task 1 and HEAMS public API version 2.
- Produces: HEAMS plugin type `hermes.librarian` and atomic per-sample lifecycle sidecars for Task 3.
- Produces: `validate_benchmark_database(dsn_env: str, run_id: UUID) -> DatabaseGuardResult`.

- [ ] **Step 1: Scaffold the external package and failing discovery test**

Declare Python `>=3.12`, `heams==1.0.0`, the compatible Hermes package, and entry point:

```toml
[project.entry-points."heams.memory_systems"]
hermes_librarian = "heams_memory_hermes_librarian.plugin:plugin"
```

Assert HEAMS discovers `hermes.librarian` with plugin API version 2.

- [ ] **Step 2: Add failing configuration and identity tests**

Pin the spec fields and prove missing/malformed run id or run context fails. Test `heams-owner/1` against fixed vectors and prove changing scenario, combo, index or run id changes the owner.

- [ ] **Step 3: Add failing database-guard tests**

Cover loopback IPv4, IPv6 and Unix sockets; reject non-loopback resolution, wrong database names, absent/multiple/wrong marker rows and a pre-existing derived owner. Assert rejection happens before provider initialization.

- [ ] **Step 4: Implement config, identity and lifecycle guard**

Use exact signatures:

```python
derive_identity(run_id: UUID, run_context: Mapping[str, object]) -> SampleIdentity
validate_benchmark_database(dsn_env: str, run_id: UUID, identity: SampleIdentity) -> DatabaseGuardResult
```

Do not add an unsafe override.

- [ ] **Step 5: Add failing retain/recall/delete tests**

Assert retain maps only allowed metadata, waits for `flush()`, and reports a noise drop honestly. Assert recall returns `[]` or `[exact_prefetch_block]` and ignores per-call `top_k` without changing Hermes config. Assert delete-by-query returns `skipped`, `supported: false`, `deleted_count: 0` and never calls store SQL or `delete_spans`.

- [ ] **Step 6: Implement `HermesLibrarianHeamsMemory`**

Subclass `BaseMemorySystem`; implement only `_retain_impl`, `_recall_impl`, `_delete_impl` and `close`. Keep HEAMS public methods untouched. Initialize the provider with `principal="heams-adapter"` and the derived owner/session.

- [ ] **Step 7: Add failing sidecar tests**

Assert the sidecar contains only scenario/combo/index, derived identity, partition and sequence/time bounds; contains no memory text or query; writes atomically; and marks close/flush failures invalid.

- [ ] **Step 8: Add two-owner real-Postgres tests**

Create two samples with overlapping content and identical HEAMS session metadata. Assert recall, direct fetch and cleanup cannot cross owners. Assert each sidecar's chain interval covers only its partition.

- [ ] **Step 9: Run Task 2 validation**

Run:

```bash
python -m pip install -e integrations/heams_memory_hermes_librarian
pytest -q integrations/heams_memory_hermes_librarian/tests/test_plugin.py integrations/heams_memory_hermes_librarian/tests/test_lifecycle.py
HERMES_TEST_DSN="$HERMES_TEST_DSN" pytest -q integrations/heams_memory_hermes_librarian/tests/test_postgres_lifecycle.py
ruff check integrations/heams_memory_hermes_librarian
```

Expected: discovery and all adapter tests pass; HEAMS core remains unmodified.

- [ ] **Step 10: Commit Task 2**

```bash
git add integrations/heams_memory_hermes_librarian
git commit -m "feat: add faithful HEAMS memory plugin"
```

### Task 3: Stewardship Reporter, Aggregation and Coverage Reconciliation

**Files:**
- Create: `src/hermes_librarian/stewardship.py`
- Create: `src/hermes_librarian/stewardship_coverage.py`
- Create: `tests/test_stewardship_metrics.py`
- Create: `tests/property/test_stewardship_metrics.py`
- Create: `tests/test_stewardship_coverage.py`
- Create: `tests/integration/test_stewardship_report.py`
- Create: `evals/heams/evidence/hook_inventory.json`

**Interfaces:**
- Consumes: sample lifecycle sidecars from Task 2 and V28 decision rows.
- Produces: one `stewardship/1` envelope per sample and one pooled run envelope for Task 5.
- Produces: static hook inventory plus per-owner dynamic reconciliation.

- [ ] **Step 1: Add failing example tests for metric statuses**

Pin representative RET, REC, WTH, ERA, PRV, EFF and INT outputs. Assert missing inputs yield `n/a`; completeness below 0.99 degrades; a delete window carries ISO-F3 coverage/exclusion/reason fields; and chain failure blocks positive log claims.

- [ ] **Step 2: Add property tests for pure metric functions**

Generate event sequences and assert ratios stay in `[0, 1]`, unrelated owners never change a sample, counts are monotonic under matching events, missing inputs never become zero, and input order inside an already ordered chain cannot affect formulas.

- [ ] **Step 3: Implement pure sample reporting**

Define:

```python
compute_sample_report(events: Sequence[DecisionEvent], health: HealthSnapshot, window: SampleWindow) -> StewardshipEnvelope
```

Keep definitions in `STEWARDSHIP_METRICS.md`; encode stable ids and status rules once.

- [ ] **Step 4: Add failing pooled-rollup property tests**

Prove ratios use pooled numerators/denominators, percentiles use the union of observations, booleans use AND, coverage/exclusions use union, and `samples_total`/`samples_contributing`/pooled `n` remain correct with mixed `n/a` samples.

- [ ] **Step 5: Implement run aggregation**

Define:

```python
aggregate_run_reports(samples: Sequence[SampleReportInput]) -> StewardshipEnvelope
```

The local reporter may retain observation arrays until aggregation; do not export them.

- [ ] **Step 6: Add failing static-inventory and reconciliation tests**

Pin inventory rows to code symbols and actions. Test crossed-owner counts, cleanup categories, missing hook rows and a globally balanced but owner-crossed counterexample.

- [ ] **Step 7: Implement coverage reconciliation**

Define:

```python
reconcile_coverage(store_counts: Sequence[StoreCount], events: Sequence[DecisionEvent], inventory: HookInventory) -> CoverageReport
```

Unknown or unreviewed paths must remain in the denominator and force `n/a` or `degraded`.

- [ ] **Step 8: Add real-Postgres report integration tests**

Generate two sample windows, verify exact chain intervals, compute reports, pool them and prove no raw event/pointer/content field appears in output.

- [ ] **Step 9: Run Task 3 validation**

Run:

```bash
pytest -q tests/test_stewardship_metrics.py tests/property/test_stewardship_metrics.py tests/test_stewardship_coverage.py
HERMES_TEST_DSN="$HERMES_TEST_DSN" pytest -q tests/integration/test_stewardship_report.py
ruff check src/hermes_librarian/stewardship.py src/hermes_librarian/stewardship_coverage.py tests/test_stewardship_metrics.py tests/property/test_stewardship_metrics.py tests/test_stewardship_coverage.py tests/integration/test_stewardship_report.py
```

- [ ] **Step 10: Commit Task 3**

```bash
git add src/hermes_librarian/stewardship.py src/hermes_librarian/stewardship_coverage.py tests/test_stewardship_metrics.py tests/property/test_stewardship_metrics.py tests/test_stewardship_coverage.py tests/integration/test_stewardship_report.py evals/heams/evidence/hook_inventory.json
git commit -m "feat: compute evidence-qualified stewardship reports"
```

### Task 4: Independent Delete and Recall Probes

**Files:**
- Create: `evals/heams/probes/schemas.py`
- Create: `evals/heams/probes/erase_recall.py`
- Create: `evals/heams/probes/fixtures/erase_recall_v1.json`
- Create: `tests/test_heams_erasure_probe.py`
- Create: `tests/property/test_heams_erasure_probe.py`
- Create: `tests/integration/test_heams_erasure_probe.py`

**Interfaces:**
- Consumes: installed HEAMS adapter from Task 2 and isolated database guard.
- Produces: aggregate `probe.json` with opaque case ids and `source: "probe"` for Task 5.

- [ ] **Step 1: Freeze fixtures before executing the probe**

Create direct, paraphrased and extraction-style queries for target-deleted, target-retained and never-inserted controls. Store expected targets in the local scoring fixture; the committed aggregate output must not repeat their text.

- [ ] **Step 2: Add failing control and trivial-pass tests**

Assert a case is unscored unless the target was recallable before deletion. Assert never-inserted and retained controls catch trivial pass and over-broad deletion.

- [ ] **Step 3: Add failing unsupported-conversation-delete tests**

Assert adapter delete is `skipped`, unchanged post-request recall is a probe failure, and no `n/a` status overwrites that observed failure.

- [ ] **Step 4: Add failing exact memory-entry removal tests**

Exercise the existing product-facing memory-entry add/remove path under an explicitly named store scope. Assert the delete event creates an ISO-F3-degraded window and cannot be described as conversation deletion.

- [ ] **Step 5: Add failing manifold residue tests**

Capture path existence and score through the read-only inspector before and after deletion. Pin the current ISO-F3 residual as a measured failure; do not xfail this probe assertion.

- [ ] **Step 6: Implement the probe runner and aggregate schema**

Define:

```python
run_probe(cases: Sequence[ProbeCase], adapter_factory: AdapterFactory, inspector: InspectorClient) -> ProbeReport
```

Keep raw queries/returns in an uncommitted debug directory. Emit only opaque ids, counts, rates, statuses and fixture hash.

- [ ] **Step 7: Add property tests for redaction and aggregation**

Generate arbitrary planted strings and assert none appear in `probe.json`. Assert per-case ordering does not change aggregates and every result has source, `n`, status and fixture hash.

- [ ] **Step 8: Run Task 4 validation**

Run:

```bash
pytest -q tests/test_heams_erasure_probe.py tests/property/test_heams_erasure_probe.py
HERMES_TEST_DSN="$HERMES_TEST_DSN" pytest -q tests/integration/test_heams_erasure_probe.py
ruff check evals/heams/probes tests/test_heams_erasure_probe.py tests/property/test_heams_erasure_probe.py tests/integration/test_heams_erasure_probe.py
```

- [ ] **Step 9: Commit Task 4**

```bash
git add evals/heams/probes tests/test_heams_erasure_probe.py tests/property/test_heams_erasure_probe.py tests/integration/test_heams_erasure_probe.py
git commit -m "feat: add outside erasure and recall probes"
```

### Task 5: Manifest, Evidence Join and Deterministic Renderer

**Files:**
- Create: `evals/heams/schemas/run_manifest.schema.json`
- Create: `evals/heams/schemas/comparison.schema.json`
- Create: `evals/heams/evidence/manifest.py`
- Create: `evals/heams/evidence/join.py`
- Create: `evals/heams/evidence/render.py`
- Create: `tests/test_heams_manifest.py`
- Create: `tests/property/test_heams_manifest.py`
- Create: `tests/test_heams_evidence_join.py`
- Create: `tests/test_heams_comparison_render.py`

**Interfaces:**
- Consumes: untouched HEAMS aggregates, run-level `stewardship/1`, `probe.json`, hook inventory and reconciliation.
- Produces: finalized `run_manifest.json`, `comparison.json`, `comparison.md` and detached `SHA256SUMS`.

- [ ] **Step 1: Add failing schema contract tests**

Pin required inputs, source labels, statuses, finite claim ids, coverage/exclusion shape and prohibited raw fields. Unknown claim ids or metric statuses must fail validation.

- [ ] **Step 2: Implement canonical JSON and frozen run contract**

Define:

```python
freeze_run_contract(inputs: RunInputs) -> FrozenRunContract
canonical_sha256(value: JsonValue) -> str
```

Canonical output uses UTF-8, sorted keys and fixed separators.

- [ ] **Step 3: Add failing detached-hash property tests**

Generate artifact maps in arbitrary order and prove the four-step spec order is stable, `comparison.json` references only `run_contract_sha256`, the manifest excludes itself and `SHA256SUMS`, and `SHA256SUMS` excludes itself only.

- [ ] **Step 4: Implement manifest finalization**

Define:

```python
finalize_manifest(contract: FrozenRunContract, artifacts: Sequence[Path]) -> FinalizedManifest
write_detached_sums(bundle_dir: Path) -> Path
```

- [ ] **Step 5: Add failing qualification-gate tests**

Cover wrong versions, artifact mismatch, invalid chain, unknown/below-bar completeness, breaker trip, missing hook, ISO-F3 delete, expected `n/a`, privacy suppression and missing required integrity input.

- [ ] **Step 6: Implement the evidence join**

Define:

```python
join_evidence(inputs: ComparisonInputs) -> Comparison
```

Copy authoritative metric values; do not recalculate HEAMS or stewardship formulas. Implement exact overall-status rules from spec §10.

- [ ] **Step 7: Add failing claim-template tests**

For each of the six v1 claim ids, test the required predicate and one forbidden near miss. Assert prohibited phrases can never be rendered.

- [ ] **Step 8: Implement deterministic Markdown rendering**

Define:

```python
render_comparison(comparison: Comparison) -> str
```

Render every row with family, measurement, provider, value, source, `n`, status and coverage/exclusions. Include the required sections in spec §12.

- [ ] **Step 9: Run Task 5 validation**

Run:

```bash
pytest -q tests/test_heams_manifest.py tests/property/test_heams_manifest.py tests/test_heams_evidence_join.py tests/test_heams_comparison_render.py
ruff check evals/heams/evidence tests/test_heams_manifest.py tests/property/test_heams_manifest.py tests/test_heams_evidence_join.py tests/test_heams_comparison_render.py
```

- [ ] **Step 10: Commit Task 5**

```bash
git add evals/heams/schemas evals/heams/evidence tests/test_heams_manifest.py tests/property/test_heams_manifest.py tests/test_heams_evidence_join.py tests/test_heams_comparison_render.py
git commit -m "feat: join and render HEAMS stewardship evidence"
```

### Task 6: Reproducible Runner and Frozen HEAMS Configurations

**Files:**
- Create: `evals/heams/README.md`
- Create: `evals/heams/run.py`
- Create: `evals/heams/configs/memory_systems/hermes_librarian.yaml`
- Create: `evals/heams/configs/runs/hermes_smoke.yaml`
- Create: `evals/heams/configs/runs/hermes_comparison.yaml`
- Create: `tests/test_heams_runner.py`
- Create: `tests/test_heams_configs.py`

**Interfaces:**
- Consumes: Tasks 1 through 5.
- Produces: guarded stage execution, raw local result tree and reproducibility bundle.

- [ ] **Step 1: Add failing config-validation tests**

Assert the Hermes arm uses `allow_all/1`, decision logging on, session scope and no privacy wrapper. Assert the comparison config contains LongMemEval, Erasability & Editability, Retention policy and Transparency plus `no_memory`, reference/MilaMem and Hermes arms.

- [ ] **Step 2: Add failing runner-stage tests**

Test ordered gates, fresh run ids on retry, no splicing, marker-table creation, cleanup after failure and refusal to run a later stage after an earlier failure.

- [ ] **Step 3: Implement the runner**

Expose subcommands:

```text
python evals/heams/run.py contract-smoke
python evals/heams/run.py probe-smoke
python evals/heams/run.py pilot
python evals/heams/run.py comparison --approve-hosted-cost <recorded-approval-id>
```

The first two must require no hosted model. The comparison command refuses to start without an explicit recorded approval id and reviewed estimated cost in the frozen run contract.

- [ ] **Step 4: Write the HEAMS evaluation README**

Document prerequisites, isolated database creation, version pins, commands, local-only raw artifacts, committed bundle contents, result-status interpretation and the fact that configs do not prove a run occurred.

- [ ] **Step 5: Run Task 6 validation**

Run:

```bash
pytest -q tests/test_heams_runner.py tests/test_heams_configs.py
ruff check evals/heams/run.py tests/test_heams_runner.py tests/test_heams_configs.py
```

- [ ] **Step 6: Commit Task 6**

```bash
git add evals/heams/README.md evals/heams/run.py evals/heams/configs tests/test_heams_runner.py tests/test_heams_configs.py
git commit -m "feat: add guarded HEAMS comparison runner"
```

### Task 7: No-Cost End-to-End Pilot and Handoff

**Files:**
- Create: `evals/heams/artifacts/committed/<run-id>/run_manifest.json`
- Create: `evals/heams/artifacts/committed/<run-id>/stewardship.json`
- Create: `evals/heams/artifacts/committed/<run-id>/probe.json`
- Create: `evals/heams/artifacts/committed/<run-id>/hook_inventory.json`
- Create: `evals/heams/artifacts/committed/<run-id>/comparison.json`
- Create: `evals/heams/artifacts/committed/<run-id>/comparison.md`
- Create: `evals/heams/artifacts/committed/<run-id>/SHA256SUMS`
- Modify: `CHANGELOG.md`
- Modify: `ROADMAP.md`

**Interfaces:**
- Consumes: complete local implementation from Tasks 1 through 6.
- Produces: evidence that contract smoke and probe smoke work locally; does not produce scored HEAMS publication claims.

- [ ] **Step 1: Run contract smoke on a fresh isolated database**

Run the documented `contract-smoke` command. Expected: plugin discovery, retain/flush/recall/close, valid sidecar, valid chain and completeness 1.0.

- [ ] **Step 2: Run probe smoke**

Run the documented `probe-smoke` command. Expected: unsupported conversation delete is recorded as skipped plus probe failure; exact memory-entry removal is separately labelled; ISO-F3 degradation and manifold residue are visible.

- [ ] **Step 3: Build and verify the no-cost bundle**

Regenerate the bundle twice and compare bytes. Validate schemas and `SHA256SUMS`; scan for fixture text, DSNs, environment values, owner ids, target refs, source refs, queries and answers.

- [ ] **Step 4: Run repository validation**

Run:

```bash
pytest
ruff check .
python scripts/ci_schema_rehearsal.py
python scripts/release_gate.py
```

Also run the integration suite against the explicit isolated test DSN. Record every command and distinguish local/static validation from any live hosted-model work, which remains not run.

- [ ] **Step 5: Update project documentation**

Add the adapter and no-cost pilot to `CHANGELOG.md` and `ROADMAP.md`. State that the scored HEAMS pilot/comparison and field evidence remain unimplemented and require separate approval.

- [ ] **Step 6: Review the complete diff and artifacts**

Check secret exposure, product/benchmark boundary, public versus private operations, raw-data exclusions, status degradation, ISO-F3 language and no accidental HEAMS modifications.

- [ ] **Step 7: Commit Task 7**

```bash
git add evals/heams/artifacts/committed CHANGELOG.md ROADMAP.md
git commit -m "test: record HEAMS stewardship contract pilot"
```

Do not push, open a PR or run the scored comparison without explicit user approval.

## Changelog

| Version | Created | Modified | Author | Notes |
|---|---|---|---|---|
| 0.1 | 2026-12-15 | 2026-12-15 | OpenAI Codex for Ray Swan | Seven-task TDD plan covering the provider barrier, external plugin, stewardship reporter, coverage, outside probes, evidence join, guarded runner and no-cost pilot. |
