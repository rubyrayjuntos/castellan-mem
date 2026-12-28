# Sprint AD planned PR-to-tier matrix

**Authority:** Ray's [#394 decision](https://github.com/rubyrayjuntos/hermes-librarian/issues/394); [normative routing policy](pr-validation.md). **Implementation owner:** #411. **All tiers: zero PR-time benchmarks.** This map covers existing scope records and all 26 authored packets, not a promise that each issue produces exactly one PR.

## How to use this map

The tier below is the expected tier for the named planned path scope. A parent spanning multiple implementations takes its strictest planned tier; a separate pure-text contract PR may be Tier 0 if its complete actual paths qualify. This is not permission to lower a mixed PR using its issue number. Labels, packet keys and authors cannot override full-diff path routing.

Files listed as proposed must be confirmed before coding. #392 supplies the actual checkout, source/artifact pins, authorized targets and safe commands. #411 must turn this reviewed inventory into explicit path rules; unknown/unmapped/ambiguous/missing diffs default to Tier 2. Changes to dependency/runtime defaults, package contents, fixtures/schemas/configs or runnable examples take Tier 2 even if grouped with documentation or metadata.

| Issue | Packet / scope | Planned target paths or surfaces | Expected tier / split rule |
|---|---|---|---|
| #378 | Beta release Deliverable | All required child scopes; final candidate evidence | 2 for combined implementation; text-only dossier updates 0; pre-release benchmark gate separate |
| #388 | B-12 workstream | Embedding source and property/integration tests | 2 |
| #387 | B-17 workstream | `src/castellan/` lifecycle/session operations and tests | 2 |
| #382 | Distribution workstream | Package contents/build metadata, installed-artifact and release delivery | 2 combined; dedicated isolated metadata/scaffolding may qualify for 1 |
| #353 | Adapter workstream | Adapter source, host configuration and integration tests | 2 |
| #381 | Evaluation workstream | Trace source, evaluation tooling, schemas/fixtures, CI/evidence | 2 combined; isolated non-runtime tooling may qualify for 1 |
| #389 | Identity/migration workstream | Runtime/config/package/path changes and external rename evidence | 2 combined; pure-text inventory/operator records 0 |
| #383 | CLI/documentation workstream | CLI/install source and runnable examples, README/contracts | 2 combined; pure-text documentation 0 |
| #392 | A0 assumption validation | Proposed `docs/reports/sprint-ad-readiness.md` and safe prose inventory | 0 for report-only diff; new isolated discovery tooling 1; configs/fixtures/runtime changes 2 and outside read-only discovery scope |
| #393 | D0 fragment integration | Contract Markdown, `docs/specs/fragments/`, index and governing prose | 0 with spec-index check; bounded generator code/unit changes 1 only if separately approved; fixtures/schemas 2 |
| #394 | G-CI decision | `docs/ops/pr-validation.md`, this matrix, `GOVERNANCE.md`, `RELEASE_CRITERIA.md` | 0; workflow/router/protection changes excluded |
| #395 | RC acceptance contract | Criteria/checklist/spec Markdown | 0; no executed-gate status inferred |
| #396 | F1 real endpoint compatibility | `src/castellan/` embedding and HTTP/property/integration tests | 2; real benchmark suites still absent from PR CI |
| #397 | F2 session-end lifecycle | `src/castellan/` lifecycle/operations and relevant tests | 2 |
| #398 | P1 packaging contract | Proposed shared `AD-PACKAGE.md` and design Markdown | 0; isolated dedicated package metadata 1; runtime/dependency changes 2 |
| #399 | P2 core artifacts | `pyproject.toml`, package discovery/contents/assets and packaging tests | 2 for artifact boundary/content changes; only explicitly isolated non-runtime metadata/scaffolding 1 |
| #400 | E1 recovered evaluation assets | Evaluation tooling, provenance and frozen assets | 2 where fixtures/config/schema/corpus assets enter; prose inventory 0, isolated non-runtime tooling/unit work 1 |
| #401 | E4 secure tracking/runner | Tracking/verification tooling, runner configs and evidence schemas | 2 for config/schema/service-integration scope; isolated tooling/unit-only PR 1 |
| #402 | E2 paired runner | Runner/tooling plus case/input/evidence schemas and fixtures | 2 for mapped schema/fixture scope; isolated non-runtime runner scaffolding 1 |
| #403 | P3 independent core install | Installed-artifact conformance and disposable-store integration tests | 2 |
| #404 | H1 thin adapter | Adapter source/build boundary/public API conformance tests | 2; pure-text mapping design split 0 |
| #405 | C1 common CLI | Installed entry points, installer/orchestration and CLI examples/tests | 2; pure-text command contract split 0 |
| #406 | H2 host installer | Adapter install/config/profile registration and lifecycle tests | 2 |
| #407 | H3 adapter acceptance | Actual host/installed-artifact integration tests and observed evidence | 2 for executable acceptance; prose-only evidence record 0 |
| #408 | N1 identity inventory | Proposed identity-map Markdown and operator prose | 0; structured config/fixture map consumed at runtime or schema change 2; isolated non-runtime reporting tool 1 |
| #409 | N4 active naming | Assigned runtime/package/config/env/service/assets and relevant tests | 2; metadata-only exceptions require explicit path isolation |
| #410 | N2 migration/restore | Config/identity migration helpers, restore/integration fixtures/tests | 2 |
| #411 | E5 CI router/aggregator | `.github/workflows/`, `scripts/pr_classifier.py`, router/aggregate control tooling and isolated unit tests | 1 for routing/control-plane-only changes with router/aggregator integrity; 2 if any runtime/schema/config/fixture path is also changed or classification is uncertain |
| #412 | R1 release artifacts | Release workflow/gate tooling plus artifact compatibility/provenance schema | 2 for schema/installed artifact acceptance; isolated workflow/control tooling 1 with integrity checks |
| #413 | N3 external rename | External operator action plus active references/config/watch consumers | 2 for executable/config/workflow-coupled reference changes; prose-only operator log 0; external rename requires separate authorization |
| #414 | E3 trace/metrics | Core trace path, metric tooling, golden fixture/config/identity handling | 2; isolated deterministic non-runtime metric unit work 1 |
| #415 | E6 measured quality proposal | Clean baseline configuration/artifacts and policy proposal | 2 for baseline config/schema/fixture changes; prose-only measured decision proposal 0; measurements belong to release evidence stage |
| #416 | E7 public reproduction | Runbook/evidence links/export tooling and reproducible inputs | 1 for isolated non-runtime exporter/tooling; 0 prose-only; 2 for executable doc examples, schemas/configs/fixtures or runtime paths |
| #417 | D1 final docs/CLI | README/reference prose, real runnable API/CLI examples and verification | 2 for runnable examples/behavior validation; pure-text navigation/claims reconciliation split 0 |

## Routing acceptance examples

| Complete diff | Expected routing |
|---|---|
| Reviewed prose-only governance/policy Markdown | Tier 0; classifier + stable aggregate, no code/environment/benchmark checks |
| Pure contract text in `docs/specs/` | Tier 0 plus existing spec-index integrity validation; no environment/benchmark checks |
| Isolated unit test or non-runtime reporting tool on explicitly mapped paths | Tier 1; fast static/unit checks, no environment/benchmark checks |
| Router/aggregator workflow/control code only | Tier 1 plus router/aggregator integrity tests; no benchmark invocation |
| Runtime source together with prose or tooling | Tier 2; full environment/integration, no benchmarks |
| Runnable example under `docs/`, fixture, schema, migration or runtime config | Tier 2 regardless of directory name |
| Mixed-purpose dependency/packaging file with uncertain impact | Tier 2; filename alone cannot establish isolated metadata |
| Unknown path, incomplete diff, rename hiding code or ambiguous queue update | Tier 2 conservative fallback; no benchmark invocation |
| Dedicated exact-candidate pre-release qualification | Separate release gate, not a PR tier; proto-benchmark and required verified MLflow/artifact evidence |

No measured CI savings, deployed router, protected-check change, run availability or Beta acceptance is claimed by this matrix. Existing workflow remains unchanged until #411. Maintainer acceptance of this matrix does not authorize arbitrary new paths, resources or external operations.
