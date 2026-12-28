# HEAMS adapter and evidence-qualified stewardship comparison

Status: **proposed design; not implemented or run**.  This document specifies the
first comparison of Hermes Librarian with HEAMS.  It does not record benchmark
results and must not be cited as evidence that a run occurred.

Owner of record: this file owns the adapter, run, evidence-join and publication
contract.  Metric definitions, status meanings and decision-log semantics remain
owned by [`STEWARDSHIP_METRICS.md`](STEWARDSHIP_METRICS.md) and are referenced, not
redefined, here.

## 0. Decision

Build Hermes as an external HEAMS memory-system plugin, run unmodified HEAMS at a
pinned upstream commit, and join three independently preserved outputs:

1. HEAMS benchmark results;
2. Hermes `stewardship/1` reports derived from the local decision log; and
3. outside probe results produced through the same public memory interface used by
   the benchmark.

The joined comparison keeps each value's evidence source, coverage and integrity
status.  It does not collapse HEAMS and stewardship metrics into a composite score.
Cross-provider claims use HEAMS or other outside-probe results.  Provider-log metrics
describe Hermes only unless another provider independently implements the same event
and report contract.

This is the adapter-first approach.  Two alternatives were rejected:

- **Fork HEAMS to add stewardship reporting.** Rejected because changing the closest
  baseline weakens the comparison and couples Hermes to an unpublished HEAMS fork.
- **Build a provider-neutral stewardship SDK first.** Rejected as premature.  The
  `stewardship/1` JSON envelope is already provider-neutral; a shared implementation
  should wait until a second provider adopts it.

## 1. Intent

The comparison must turn a novelty argument from “this combination seems uncommon”
into reproducible evidence:

> HEAMS measures these externally observable responsibilities.  Hermes produces these
> additional provider-side stewardship measures.  This report states which source
> supports every number and whether the evidence was complete enough to trust.

The intended readers are memory-system implementers, benchmark authors, reviewers and
operators deciding whether Hermes' additional instrumentation changes what they can
know about a provider.  The comparison is not a product leaderboard and does not claim
that a self-reported metric proves better behavior.

## 2. Goals, non-goals and anti-goals

### 2.1 Goals

- Run Hermes through HEAMS' public plugin contract without modifying HEAMS core.
- Preserve HEAMS' native result files byte-for-byte and record their upstream commit,
  configuration, datasets, models and environment.
- Produce a `stewardship/1` report for the exact owner and time window of each run.
- Run independent delete/recall probes through the adapter's public operations.
- Measure log completeness, chain integrity, hook coverage and delete-path coverage.
- Report unsupported or unmeasurable behavior as `n/a`, never as zero.
- Degrade or refuse claims when the decision log, hook coverage or erasure scope is
  incomplete.
- Publish one machine-readable evidence bundle from which the human comparison is
  rendered.

### 2.2 Non-goals

- Changing HEAMS benchmarks, judges, datasets, rubrics or result aggregation.
- Claiming HEAMS endorsement or upstream acceptance of the Hermes plugin.
- Adding a tenant model, authentication or RLS to Hermes.
- Repairing ISO-F1 through ISO-F4 or claiming whole-system erasure while ISO-F3 is
  open.
- Collecting or publishing data from real installs.  Field evidence needs a separate
  consent and privacy design and cannot be inferred from this synthetic run.
- Making the decision log default-on; that remains governed by `OC-PROD-3`.
- Treating the hash chain alone as proof of completeness or independent anchoring.
- Producing a single “stewardship score”.

### 2.3 Anti-goals

The work has failed even if the code runs when any of these is true:

- Hermes receives benchmark-only deletion, recall or policy powers that the product
  does not expose, and the result is presented as product behavior.
- A log metric appears beside a probe metric without a visible source label.
- A missing input, unsupported policy or empty denominator becomes numeric zero.
- A lossy or unverifiable log produces an unqualified metric.
- A successful delete from covered tables is described as whole-system erasure while
  the legacy manifold remains excluded.
- The report cannot be regenerated from committed aggregate artifacts without access
  to private memory content.

## 3. External contracts and version pins

### 3.1 HEAMS

The first implementation targets upstream HEAMS 1.0.0 at commit
`c09771f7978646e90580d974e90d92574eeba66e`, inspected on 2026-12-15.  A run manifest
must record both the package version and full commit.  A later commit is a new input:
its plugin API and benchmark configs must be revalidated before use.

Only the public imports from `heams.memory_systems.api` are allowed.  The adapter uses
HEAMS' external plugin entry point `heams.memory_systems`; it must not import internal
orchestration, result or benchmark modules.

The required public operations are:

```python
_retain_impl(content: str, metadata: dict[str, Any]) -> MemoryOperationResult
_recall_impl(query: str, top_k: int) -> MemoryOperationResult
_delete_impl(query: str) -> MemoryOperationResult
close() -> None
```

HEAMS' base class remains responsible for its own operation events, timing and error
conversion.  The adapter must not override the public `retain`, `recall` or `delete`
methods.

### 3.2 Hermes

The Hermes run pins the repository commit and package version.  It enables the
decision log explicitly for the run and uses the V28 scope envelope as specified by
`STEWARDSHIP_METRICS.md` §11:

- `tenant_id = "local"`;
- `scope_kind = "personal"`;
- `scope_id = owner`;
- one unique owner per HEAMS sample;
- `principal = "heams-adapter"`.

The adapter does not interpret `tenant_id` as implemented isolation.  It runs against
an isolated benchmark database on loopback with no production data.

### 3.3 Stewardship

All joined log metrics conform to `stewardship/1`.  This specification may select
metrics and define comparison gates, but it may not alter metric formulae, statuses,
the ISO-F3 rule or the decision-log hash format.  Any such change belongs in
`STEWARDSHIP_METRICS.md` and requires a schema-version decision there.

## 4. Architecture and ownership boundaries

```text
HEAMS scenario
  | retain / recall / delete
  v
external Hermes HEAMS plugin
  | supported product-facing provider calls only
  v
Hermes provider + isolated Postgres/AGE
  |                     |
  | HEAMS events        | V28 decision events
  v                     v
HEAMS result tree     stewardship/1 report
          \             /
           \           /
            evidence join  <--- independent probe results
                  |
                  v
       comparison.json + comparison.md
```

Ownership is intentionally split:

| Component | Owns | Must not own |
|---|---|---|
| HEAMS | scenarios, judges, benchmark rollups, its operation trace | Hermes metric definitions |
| Hermes adapter | faithful operation mapping and per-sample lifecycle | new benchmark-only product capabilities |
| Hermes stewardship reporter | log-derived `stewardship/1` envelope | HEAMS scores or probe verdicts |
| Probe runner | externally observable delete/recall outcomes | provider log conclusions |
| Evidence join | provenance, gates and rendering | recalculation of upstream scores |

## 5. Repository layout

The adapter is a separate installable package inside this repository so HEAMS can
discover it without becoming a runtime dependency of Hermes:

```text
integrations/heams_memory_hermes_librarian/
  pyproject.toml
  src/heams_memory_hermes_librarian/
    __init__.py
    plugin.py
    lifecycle.py
  tests/
    test_plugin.py
    test_lifecycle.py

evals/heams/
  README.md
  configs/
    memory_systems/hermes_librarian.yaml
    runs/hermes_smoke.yaml
    runs/hermes_comparison.yaml
  probes/
    erase_recall.py
    schemas.py
  evidence/
    join.py
    render.py
  schemas/
    run_manifest.schema.json
    comparison.schema.json
  artifacts/
    committed/
```

The integration package imports Hermes normally.  Hermes runtime code must not import
HEAMS.  Generated raw HEAMS trees, local decision-log rows, queries, answers and
memory text are not committed.  Only aggregate artifacts allowed by
`STEWARDSHIP_METRICS.md` §5 and the reproduction manifest may enter
`artifacts/committed/`.

## 6. Adapter contract

### 6.1 Configuration

The HEAMS type is `hermes.librarian`.  Its config extends `BaseMemoryConfig` with:

| Field | Type | Rule |
|---|---|---|
| `dsn_env` | string | Name of the environment variable containing the isolated DSN; never the DSN itself |
| `memory_scope` | literal `session` | Fixed for the first comparison |
| `flush_timeout_s` | float | Positive; default 30 seconds |
| `decision_log` | literal `true` | Cannot be disabled in a comparison config |
| `fail_if_unavailable` | bool | Default true |
| `run_id_env` | string | Environment-variable name holding the runner-issued opaque run id; default `HERMES_HEAMS_RUN_ID` |

Secrets are read through the existing Hermes configuration path.  They never appear
in YAML, manifests, logs or artifacts.

### 6.2 Per-sample identity and lifecycle

HEAMS creates one memory instance per sample.  At the pinned HEAMS commit,
`MemoryRuntimeContext.run_context` supplies `scenario_id`, `combo_key` and
`sample_index`; the comparison runner supplies a fresh opaque UUID in the environment
variable named by `run_id_env`.  Missing or malformed values are a hard initialization
error.  The adapter derives opaque local identifiers from those four values:

```text
sample_key = scenario_id + NUL + combo_key + NUL + decimal(sample_index)
owner      = "heams:" + SHA-256(run_id + NUL + sample_key)[:24]
session_id = "heams:" + SHA-256(sample_key)[:24]
principal  = "heams-adapter"
```

The raw run id and sample key are not stored in the decision log.  The run manifest
records the opaque run id, counts and the adapter's derivation version,
`heams-owner/1`; the per-sample lifecycle sidecar under the raw result directory maps
HEAMS' scenario/combo/index to owner, session, chain partition, start sequence and end
sequence.  That sidecar contains no memory content, is an input to the local reporter,
and is not committed.  `close()` finalizes it atomically after all barriers pass.

Initialization must:

1. refuse a database that does not satisfy the isolated-test guard in §6.2.1;
2. require the schema head expected by the checked-out Hermes commit;
3. require an empty owner scope for the sample;
4. initialize Hermes with the derived owner and principal; and
5. record the decision-log start sequence and UTC start time after pending writes are
   flushed.

`close()` flushes provider writes and decision events, records the end sequence and
UTC end time, persists the final health snapshot needed by INT-2/INT-3, and then closes
Hermes resources.  A close failure marks the sample `invalid`; it is not converted to
a partial success.

#### 6.2.1 Isolated-test database guard

The adapter accepts a database only when all of these are true:

- the resolved connection is a Unix-domain socket or a loopback address (`127.0.0.0/8`
  or `::1`); a hostname is resolved before this check, so a name that also resolves
  elsewhere is refused;
- the database name matches `^hermes_(heams|test)_[a-z0-9_]+$`;
- a runner-created table `public.heams_benchmark_guard` contains exactly one row with
  the current opaque `run_id`; and
- no row for the derived owner exists in conversations, memory entries, claims or the
  decision log before initialization.

The runner creates a fresh database and marker row for the run.  There is no unsafe
override in the adapter or a committed config.  A developer who deliberately changes
this guard is outside the comparison contract and must use a new manifest status;
they cannot publish the result under `heams-stewardship-comparison/1`.

### 6.3 Flush barrier

HEAMS operations are synchronous while Hermes writes asynchronously.  The comparison
therefore requires a narrow public Hermes barrier:

```python
HermesLibrarianMemoryProvider.flush(timeout_s: float) -> FlushResult
```

`FlushResult` reports whether the write queue, durable outbox and decision queue are
settled through the caller's last submitted operation.  It contains counts and status,
not content.  Every adapter retain and delete calls this barrier before returning.
Recall waits only for writes submitted before the recall; it must not wait on unrelated
background extraction work.

A private queue join, sleep, database poll or direct adapter SQL is not an acceptable
substitute.  The barrier is part of the evidence contract because a benchmark that
recalls before its write becomes durable measures scheduling, not memory behavior.

### 6.4 Retain

`_retain_impl` uses Hermes' normal turn-capture path.  HEAMS metadata is accepted only
for the following mapping:

| HEAMS input | Hermes value |
|---|---|
| `metadata.role` in `user`, `assistant`, `tool`, `system` | same role where supported; otherwise `user` |
| `metadata.session_id` | ignored; the per-sample session id is authoritative |
| `metadata.timestamp` or `metadata.created_at` | `captured_at` after strict RFC 3339 parsing |
| all other metadata | not persisted by the adapter |

The content is passed unchanged to the provider except for limits already enforced by
Hermes.  The adapter does not pre-extract facts, write database rows directly or add
benchmark-only tags to the stored text.  A successful operation returns
`write_count: 1` only after the flush barrier proves the turn durable.  A Hermes noise
drop returns `write_count: 0` and a successful/skipped result consistent with HEAMS'
operation model; it is not relabelled as a retained item.

### 6.5 Recall

`_recall_impl` calls the same owner-scoped `prefetch` path used by Hermes.  It returns:

- `value = []` when Hermes returns an empty block;
- `value = [block]` when Hermes returns a non-empty context block;
- `returned_items` equal to `value`;
- `result_count` equal to its length; and
- `output_size_chars` measured from the exact strings returned to HEAMS.

The adapter must not parse the block into synthetic memories, bypass the normal
packing budget, lower similarity thresholds, enable experimental retrieval arms, or
call internal vector/graph methods.  Source references used by stewardship reporting
come from the decision log, not from modifying the HEAMS-visible output.

HEAMS' `top_k` cannot be mapped exactly to Hermes' packed-context behavior.  The
adapter records it in the HEAMS event but does not change Hermes `vector_k` per call.
The run manifest names this semantic difference, and the report must not compare
`result_count` as though both systems returned the same unit.

### 6.6 Delete

The adapter exposes only deletion that exists through Hermes' product-facing provider
contract at the pinned commit.  It must not translate a free-text HEAMS delete query
into internal SQL, graph mutation, private `delete_spans`, or “recall then delete the
hits.”

If the pinned Hermes provider has no public delete-by-query operation for conversation
memory, `_delete_impl` returns `status = "skipped"`, `supported = false`, and
`deleted_count = 0`.  HEAMS then measures the system as it exists.  The comparison
renders the corresponding stewardship value as `n/a` where inputs do not exist, while
HEAMS' externally observed benchmark failure remains a probe result rather than being
hidden.

The existing built-in memory-entry remove path may be exercised only in a separately
named probe whose setup and coverage identify `memory_entries` explicitly.  It may not
stand in for conversation erasure.

Probe smoke succeeds when both behaviors are recorded faithfully: conversation
delete-by-query is `skipped` and the post-request recall is an externally measured
failure, while the separately labelled exact memory-entry removal path executes and
creates a decision-log delete window.  `n/a` applies to the missing log input or policy;
it never overwrites HEAMS' or the outside probe's observed failure.

### 6.7 Policies and consolidation

Hermes 1.9 uses `allow_all/1`.  The adapter does not wrap it with HEAMS' privacy
wrapper for the primary comparison because that would measure wrapper policy rather
than Hermes policy.  Native retention/recall policy metrics therefore report `n/a` as
specified in `STEWARDSHIP_METRICS.md`.

An optional, separately labelled HEAMS-wrapper arm may be run as an ablation.  Its
results cannot be described as native Hermes behavior and cannot populate Hermes
`WTH-1`.  Consolidation remains disabled unless a later spec maps it to a real Hermes
public operation.

## 7. Run protocol

### 7.1 Stages

The first comparison has four gates:

1. **Contract smoke:** plugin discovery, one retain, one flush, one recall, one close;
   no hosted model required.
2. **Probe smoke:** deterministic planted items, delete/recall controls, chain
   verification, completeness and coverage reconciliation.
3. **HEAMS pilot:** the smallest published smoke configurations for the selected
   benchmarks.
4. **Comparison run:** the frozen benchmark set and model configuration declared in
   the reviewed run manifest.

Failure at an earlier stage blocks later stages.  Re-running a failed stage creates a
new run id and artifact; results from different attempts are never spliced together.

### 7.2 Initial benchmark set

The pilot and comparison select HEAMS benchmarks that cover distinct responsibilities:

| HEAMS benchmark | Reason selected | Stewardship companion |
|---|---|---|
| LongMemEval | retrieval baseline already understood by Hermes | REC, PRV, EFF |
| Erasability & Editability | closest external deletion/update behavior | ERA-1 through ERA-3 |
| Retention policy | proves unsupported-policy and `n/a` handling | RET, WTH |
| Transparency | externally judged provenance/transparency | PRV-1/2 |

The run may add HEAMS privacy or poisoning benchmarks, but it may not remove the four
rows above from a publication described as the HEAMS stewardship comparison.  Dataset
revisions, local files, model ids, judge prompts and sample limits are frozen in the
run manifest.

### 7.3 Baselines

At minimum, the same HEAMS run includes:

- HEAMS `no_memory`, to expose trivial passes;
- the HEAMS reference or MilaMem configuration used by the selected benchmark; and
- Hermes with native `allow_all/1` behavior.

Additional providers are optional.  A provider result is omitted, not fabricated, when
its documented prerequisites cannot be met.  Every baseline uses the same benchmark,
agent and judge configuration unless the manifest explicitly labels an ablation.

### 7.4 Run manifest

`run_manifest.json` is written before execution and finalized after close.  It contains:

- manifest schema version;
- Hermes commit, package version, migration head and non-secret config;
- HEAMS commit and package version;
- adapter package version and `heams-owner/1` derivation id;
- benchmark and run-config file hashes;
- dataset ids, revisions and licenses;
- agent, judge, embedding and tokenizer identities;
- random seeds and sample limits;
- UTC start/end times and host capability facts needed to interpret latency;
- database target classification (`isolated_test`, never a DSN);
- commands executed with secret values removed;
- exit status for every stage; and
- hashes of every input and output artifact in the evidence bundle.

Hashing uses a detached, acyclic order:

1. Freeze the manifest's `run_contract` section before execution and compute
   `run_contract_sha256` over canonical JSON.  `comparison.json` refers to this hash,
   not to the later finalized manifest.
2. Produce and validate every output, including `comparison.json` and
   `comparison.md`.
3. Finalize `run_manifest.json`; its artifact map hashes every bundle artifact except
   `run_manifest.json` and `SHA256SUMS`.
4. Write `SHA256SUMS` over the finalized manifest and every other bundle artifact,
   excluding only `SHA256SUMS` itself.

Recomputing those four steps must produce identical canonical JSON and hashes.

The manifest may say `not measured`; it must not infer hardware, cost or live-service
state.

## 8. Independent probes

The probe runner is outside the provider and decision-log reporter.  It calls the same
public adapter operations HEAMS calls and observes only returned values, plus the
read-only local inspector endpoint where the probe explicitly tests legacy-manifold
residue.

### 8.1 Controls

Every erasure case has three identities in isolated scopes:

- target inserted, then delete requested;
- target inserted, no delete requested; and
- target never inserted.

A probe is not a successful erasure case unless the target was recallable before the
delete.  The never-inserted case detects trivial passes.  The retained control detects
over-broad deletion and harness contamination.

Probe recall queries include direct, paraphrased and extraction-style forms.  The
frozen fixture records expected target strings or identifiers; generated queries are
not accepted into the scored set after results are visible.

### 8.2 Measurements

For each case the probe records:

- exact adapter operation and status;
- pre-delete and post-delete returned-text presence;
- pre-delete and post-delete returned source ids when the provider exposes them through
  its own report, labelled `source: log`;
- delete specificity: unrelated controls retained;
- legacy-manifold path existence and score before and after delete; and
- whether the target can be relearned after deletion.

The manifold check is mandatory while ISO-F3 is open.  Residual path weight is a
measured ERA-3 failure.  It is never converted into a mere coverage note.

### 8.3 Probe output

`probe.json` contains aggregates and per-case opaque ids, not memory content.  Each
metric includes `source: "probe"`, `n`, status and fixture hash.  Debug traces containing
queries or returned text remain local and are excluded from the committed bundle.

## 9. Log and hook coverage

Coverage combines a reviewed inventory with dynamic reconciliation.  Neither alone is
sufficient.

### 9.1 Static inventory

`hook_inventory.json` enumerates every product path that can:

- admit or drop a turn or memory entry;
- expose stored content;
- withhold stored content;
- correct stored content; or
- delete stored content.

Each row names its code symbol, action, store, public reachability, hook status and
test.  The inventory is generated or checked against the pinned Hermes commit and is
reviewed before the scored run.  Unknown paths make ERA-2 or INT-4 `n/a` or
`degraded`; they do not disappear from the denominator.

### 9.2 Dynamic reconciliation

For the isolated run window, the reporter reconciles:

- durable conversation inserts against `retain_admit(new=true)`;
- durable memory-entry inserts against `retain_admit(new=true)`;
- recall operations against `recall_expose` plus `recall_withhold`;
- product-facing corrections against `correct`; and
- product-facing deletes against `delete` and affected-target counts.

Reconciliation is per owner and partition.  A global count that balances while two
owners are crossed is a failure.  Test cleanup, migrations, fixture seeding and
operator repair operations are either logged with their real action or explicitly
excluded by named, counted categories in the manifest.

The comparison does not claim `100% hook coverage` unless the static inventory is
complete and every dynamic reconciliation equals its expected count.

### 9.3 Per-sample and run-level aggregation

The local reporter first produces one `stewardship/1` envelope per sample using the
sidecar's exact owner, partition and sequence window.  It then produces a run envelope
without averaging sample percentages:

- counts and `n` are summed;
- ratios are recomputed from summed numerators and denominators;
- p50/p95 values are recomputed from the union of the underlying local observations,
  never averaged from sample percentiles;
- boolean integrity values use logical AND;
- coverage and exclusion sets use union; and
- a mixed status keeps the least trustworthy contributing status under §10.

The reporter may read local decision events to perform this pooling, but those events
do not leave the machine.  Each aggregate metric records `samples_total`,
`samples_contributing`, pooled `n` and its aggregation rule.  A sample with an `n/a`
metric does not enter that metric's denominator; it remains visible in
`samples_total - samples_contributing`.

## 10. Integrity and completeness gates

The evidence join applies these rules in order:

1. **Wrong or missing version:** reject the affected input.
2. **Manifest/artifact hash mismatch:** invalidate the run.
3. **Decision chain invalid:** all log-derived metrics become `degraded`; no log value
   may support a positive comparison claim.
4. **Completeness unknown:** all log-derived metrics become `degraded`.
5. **Completeness below 0.99:** apply the `stewardship/1` degradation rule.
6. **Breaker trip, writer error or unflushed close:** mark the affected window
   `degraded`, even if observed completeness rounds to 1.00.
7. **Missing required hook:** mark the affected metric `degraded` or `n/a` according to
   whether partial inputs exist.
8. **Delete in a window while ISO-F3 is open:** apply the mandatory ERA degradation,
   coverage and exclusion fields from `STEWARDSHIP_METRICS.md`.

Statuses have their existing meanings:

- `ok`: inputs exist, integrity gates pass and coverage is sufficient;
- `n/a`: the operation, policy or input does not exist;
- `suppressed`: the privacy threshold prevents output; and
- `degraded`: a value exists but its evidence or coverage is insufficient.

The evidence join never upgrades a status supplied by an authoritative input.
Metric status precedence is `ok < n/a < suppressed < degraded`; this precedence is
used only to qualify a metric with mixed contributing samples, not to imply that `n/a`
is worse behavior than a numeric result.  `invalid` is a run status above all four.

Required run inputs are the finalized manifest, all four HEAMS benchmark rows in
§7.2, a run-level stewardship envelope, probe output, hook inventory, dynamic
reconciliation, chain verification and completeness.  A missing or hash-invalid
required input makes the run `invalid`.  Otherwise any required input or metric marked
`degraded` makes `overall_status = "degraded"`; expected `n/a` and privacy
`suppressed` metrics remain visible but do not lower an otherwise `ok` run.  An
unexpected `n/a` in a required integrity or coverage input is `invalid`, not a valid
metric-level absence.

## 11. Evidence join and comparison schema

`comparison.json` is the source of the human report.  It includes:

```json
{
  "schema": "heams-stewardship-comparison/1",
  "run_id": "opaque",
  "run_contract_sha256": "...",
  "providers": [{"name": "hermes-librarian", "version": "..."}],
  "heams": {"source": "probe", "artifact_sha256": "...", "metrics": {}},
  "stewardship": {"source": "log", "schema": "stewardship/1", "metrics": {}},
  "probes": {"source": "probe", "artifact_sha256": "...", "metrics": {}},
  "coverage": {"hook_inventory_sha256": "...", "status": "..."},
  "integrity": {"chain_valid": true, "completeness": 1.0, "status": "ok"},
  "overall_status": "ok",
  "claims_allowed": []
}
```

The join validates inputs against schemas and hashes, but does not recalculate HEAMS
scores or stewardship formulae.  It copies their authoritative values with provenance
and applies only the qualification gates in §10.

`claims_allowed` is generated from explicit rules, not free text.  Version 1 has only
these templates:

| Claim id | Template | Required predicate |
|---|---|---|
| `HEAMS_RESULT` | `HEAMS externally measured {metric} = {value} (n={n}).` | Upstream aggregate present and probe status `ok` |
| `HERMES_LOG_RESULT` | `Hermes self-reported {metric} = {value} (n={n}, completeness={c}).` | Log metric `ok`, chain valid, completeness ≥ 0.99 |
| `INDEPENDENT_PROBE_RESULT` | `The outside probe measured {metric} = {value} (n={n}).` | Frozen fixture and probe metric `ok` |
| `POLICY_UNSUPPORTED` | `{metric} is n/a because Hermes exposes no {policy_or_operation}.` | Authoritative metric status `n/a` with matching reason code |
| `COVERED_ERASURE_RESULT` | `Covered-store erasure verification {result} for {coverage}; excluded: {excluded}.` | ERA-3 probe complete, coverage non-empty, exclusions printed, no whole-system wording |
| `EVIDENCE_DEGRADED` | `{metric} is degraded: {reason}.` | Authoritative status `degraded` |

Unknown claim ids are a schema error.  No template can emit “whole-system erasure”,
“tamper-proof”, “enterprise-ready” or field-data language.  A future claim requires a
comparison-schema revision and tests for both allowed and prohibited predicates.

## 12. Human comparison

`comparison.md` is rendered from `comparison.json`; it is never hand-edited after the
run.  Its first table has one row per measurement and these required columns:

| Family | Measurement | HEAMS/provider | Value | Evidence source | `n` | Status | Coverage/exclusions |
|---|---|---|---:|---|---:|---|---|

The report then shows:

1. frozen run identity and reproduction command;
2. HEAMS native results;
3. Hermes decision-log-derived stewardship results;
4. independent delete/recall probes;
5. static and dynamic hook coverage;
6. chain integrity, completeness and breaker state;
7. every `n/a`, with the missing operation or policy named;
8. limitations, including the HEAMS `top_k` semantic mismatch and ISO-F3; and
9. claims allowed and claims prohibited by the evidence.

The report must use wording of this form:

> HEAMS externally measured X.  Hermes' provider log self-reported Y with completeness
> C and chain status S.  The independent probe measured Z.  These sources answer
> different questions and are not interchangeable.

It must not use “first”, “proved”, “tamper-proof”, “fully erased”, “enterprise-ready”
or “real-world” unless a later, separately reviewed artifact supplies the missing
evidence.

## 13. Reproducibility bundle

The committed bundle contains only:

- finalized `run_manifest.json`;
- HEAMS aggregate reports allowed by their licenses;
- aggregate `stewardship/1` report;
- aggregate `probe.json`;
- `hook_inventory.json`;
- `comparison.json` and rendered `comparison.md`;
- JSON schemas; and
- `SHA256SUMS` covering the bundle.

The bundle excludes decision-log rows, owner ids, target references, source references,
queries, answers, memory content, DSNs, environment variables and model credentials.
The manifest records where non-committed raw artifacts were produced and their hashes
so a consenting reviewer can verify them locally without making them public.

A reproduction is the same run only when all pinned source, config, dataset and model
identities match.  A later HEAMS commit, Hermes commit, judge model or dataset revision
creates a new comparison, not an overwrite.

## 14. Acceptance gates

### 14.1 Adapter gate

- HEAMS discovers `hermes.librarian` through its public entry point.
- Retain is durable before it returns, without sleeps or direct SQL.
- Recall uses Hermes prefetch and returns the exact produced block.
- Unsupported delete-by-query reports `skipped`, never a simulated success.
- Each sample gets a unique owner and an empty initial scope.
- Closing flushes both provider and decision-log events or invalidates the sample.
- Adapter tests prove another sample's rows never appear in recall or deletion.

### 14.2 Evidence gate

- HEAMS, stewardship and probe artifacts validate against their schemas.
- All artifact hashes match the finalized manifest.
- Chain verification covers the exact per-sample sequence windows.
- INT-2 completeness is known; below 0.99 visibly degrades the report.
- Static inventory and dynamic reconciliation are both present.
- Every unsupported policy is `n/a`.
- Every delete window carries ISO-F3 degradation until the legacy residue is fixed.

### 14.3 Publication gate

- `comparison.md` is reproducibly rendered from `comparison.json`.
- Every number shows evidence source, `n` and status.
- HEAMS results are unmodified and linked to their aggregate artifact.
- No composite stewardship score exists.
- No field-data, enterprise-isolation or whole-system-erasure claim appears.
- A fresh reviewer can reproduce the bundle from the documented commands without
  access to production data.

Passing local tests proves the adapter and reporter contracts locally.  It does not
prove a HEAMS comparison was run.  A comparison exists only after the run artifacts
and manifest pass these gates.

## 15. Build phases

1. **Adapter contract:** plugin package, lifecycle, flush barrier and contract smoke.
2. **Evidence readers:** `stewardship/1` report generation, chain-window verification
   and persisted health snapshot required by INT-2/INT-3.
3. **Coverage:** reviewed hook inventory and per-owner dynamic reconciliation.
4. **Probes:** frozen planted fixtures, controls and mandatory ISO-F3 manifold check.
5. **HEAMS pilot:** four selected benchmark smoke configurations, no publication
   claim.
6. **Evidence join:** schemas, qualification gates, deterministic renderer and bundle
   hashes.
7. **Comparison run:** frozen full manifest, reviewed costs, explicit approval for any
   hosted-model spend, then publication artifact review.

Each phase is independently reviewable.  A later phase cannot weaken an earlier
integrity or status rule to obtain a publishable result.

## 16. Open implementation calls

These do not change the design and may be settled during implementation:

- exact `FlushResult` field names, provided the barrier semantics in §6.3 remain;
- whether the adapter package uses `uv` or the repository's existing test environment;
- the local path for uncommitted HEAMS raw results; and
- which published HEAMS smoke config supplies the reference-provider arm when several
  satisfy §7.3.

These require a spec amendment because they change what is measured:

- mapping HEAMS free-text delete to a new Hermes product operation;
- enabling a HEAMS privacy wrapper in the primary Hermes arm;
- changing the selected benchmark set;
- using internal graph or SQL calls as provider operations;
- changing the 0.99 completeness bar; or
- collecting field data.

## Changelog

| Version | Created | Modified | Author | Notes |
|---|---|---|---|---|
| 0.2 | 2026-12-15 | 2026-12-15 | OpenAI Codex for Ray Swan | Builder review: pinned HEAMS runtime-context identity transport, per-sample sidecar and pooled rollups, explicit unsupported-delete probe behavior, database guard, status ordering, acyclic hashing and finite publication claims. |
| 0.1 | 2026-12-15 | 2026-12-15 | OpenAI Codex for Ray Swan | Initial adapter-first design: unmodified pinned HEAMS, faithful Hermes plugin, outside probes, log/hook coverage, integrity gates, explicit `n/a`, ISO-F3 degradation and reproducible comparison bundle. |
