# Sprint AD readiness check (#392)

One short report gives every later Sprint AD job the exact commits, safe test
commands, files to leave alone, and anything still missing. Read-only check,
performed 2026-12-27 by bonbon under the working rule recorded on #378. This
job fixes nothing.

## Commits (verified)

| Anchor | Full ID | Proof |
|---|---|---|
| `main` | `cb6371e562d02764d7dd1e2b8fd1770f5873779d` | `git ls-remote` on the repository, 2026-12-27 ("Merge pull request #308") |
| `v1.9.0` | `cad2703fd16b8b0b99bfb61cb2586ec58b056cf8` | `git rev-parse "v1.9.0^{commit}"`; release `v1.9.0` published 2026-12-23T01:45:29Z, target `main` (`gh release view v1.9.0`); publication record #391 |
| Frozen benchmark candidate | `9a29df580f0629de7e47cb2d8ddb59a9c2783fc6` | `git rev-parse HEAD` in the detached eval checkout |

Both starting points named on #392 (`v1.9.0` at `cad2703…`, frozen at
`9a29df58…`) match. The repository was renamed to `rubyrayjuntos/castellan-mem`
on 2026-12-27 (transaction log on #413); the old URL redirects.

## Checkouts (as found; none modified by this check)

| Checkout | State |
|---|---|
| Ray's `~/Documents/hermes-librarian` | Branch `wip/353-hermes-adapter`; its `origin/main` reads `cb6371e…` (current). The Hermes agent is actively working the adapter contracts here (Ray's direction, 2026-12-27) — left entirely alone. |
| Ray's `~/Documents/hermes-librarian-1` | `main` at `cad2703` (the v1.9.0 commit); holds four protected uncommitted documents (below). |
| Ray's `~/Documents/castellan-mvp-eval-9a29df58` | Detached HEAD at `9a29df5`; holds two protected untracked benchmark files (below). |
| Ray's `~/hm-worktrees/docs-organization` | `wip/docs-organization` at `2283f3a`. The branch merged 2026-12-24 (PR #425); this worktree is a leftover, harmless. |
| bonbon's sandbox clone | This report's branch, off `origin/main` `cb6371e`. |

## Files protected (SHA-256, before and after this check — identical)

In `~/Documents/hermes-librarian-1`:

| File | SHA-256 |
|---|---|
| `GOVERNANCE.md` (modified) | `07f59299cd9c31cf36b0b0c0da10ee90234fac93c8f55c949e6b25a7485b18f0` |
| `RELEASE_CRITERIA.md` (modified) | `5a5e70b8d748e3acd204b94b45b78e8e331a7940993e5c6235e176cf1650a8a4` |
| `docs/ops/pr-validation.md` (modified) | `29994257aff398b43c2c0651ce41de290c9f94cabdfa1d5b7aebbc9cc18a5d95` |
| `docs/ops/sprint-ad-pr-tiers.md` (untracked) | `530cd4edc12250c950df379f7a1c77c05b9af5140cf7e21f5b7b35c9d3f85a48` |

In `~/Documents/castellan-mvp-eval-9a29df58`:

| File | SHA-256 |
|---|---|
| `scripts/proto_bench_paired.py` (untracked) | `4ab142066dba4ac5090de8499b7650a9ae03b72c0adb0212f9ed7924930c94d9` |
| `tests/property/test_proto_bench_paired.py` (untracked) | `bef8c7dc7baaed6dcb9be9a70c7af0ed41bb5ae501271b098a6d26afd479c7d6` |

`git worktree list` and `git status --porcelain` for both protected locations
were captured before and after the check and are identical; all six hashes are
identical. Later jobs: leave these files alone.

## Commands work

`pytest --collect-only -q` was run in the `hermes-librarian-1` checkout (at
`cad2703`) with Ray's conda-base Python (pytest 9.2.0), with the live
connection settings unset (`HYBRID_AGE_DSN`, `PG_DSN_HERMES_TEST`,
`HERMES_LIBRARIAN_DSN`, `HERMES_LIBRARIAN_DSN_DEFAULT` removed from the
environment):

- Without `PYTHONPATH`: **2392/2778 tests collected (386 deselected), exit 0.**
- With `PYTHONPATH=src`: **2392/2778 tests collected (386 deselected), exit 0.**

`PYTHONPATH` does not change the result, and unset connection settings do not
break collection.

## Test commands (each from `.github/workflows/ci.yml` on `main`)

| Tier | Command | Source |
|---|---|---|
| Unit | `pytest -q -m "not integration"` | ci.yml:157 (integration job, final step) |
| Property | `pytest tests/property -q` | ci.yml:93 (property job) |
| Collection gate | `pytest --collect-only -q --override-ini="addopts="` | ci.yml:142 (integration job) |
| Disposable-database integration | Build `docker/Dockerfile` image, start Postgres (AGE + pgvector) on 5432, `python scripts/migrate.py --dsn "postgres://hermes@localhost:5432/hermes_test"`, then `pytest -q --migrate --override-ini="addopts=" -m "integration or store or idempotent"` with `HYBRID_AGE_DSN` / `PG_DSN_HERMES_TEST` pointing at the disposable `hermes_test` database | ci.yml:101–149 (integration job) |
| Installed package | `python scripts/ci_wheel_install.py` (builds the wheel, installs it in a clean venv) | ci.yml:216–228 (wheel job) |

## Outside needs

| Need | State |
|---|---|
| Embedding endpoint | **Seen — none external required.** Test tiers use in-process embeddings; the nightly e2e job pulls Ollama `nomic-embed-text` (ci.yml:203–211). The Beta endpoint decision is ONNX (#388). |
| Test database | **Seen.** Disposable by construction in CI (image from `docker/Dockerfile`, database `hermes_test`); local containers on Ray's machine exist for development. Never point test commands at a live database. |
| Benchmark data | **Seen.** Eval checkout and `~/Documents/castellan-mvp-eval-results-9a29df58/` on Ray's machine. |
| Local models | **Seen.** `nomic-embed-text` present on Ray's machine (embedder). No model is needed by the unit/property/integration tiers. |
| MLflow | **Not verified in this check.** No live tracking server was inspected; historical MLflow branches exist. Final-candidate MLflow coordination belongs to #381 — marked there, not here. |

## What needs Ray

Nothing for the test tiers or the contract jobs. The live Hermes switch to the
adapter remains Ray's explicit yes (#378). MLflow verification is deferred to
#381 as recorded above (written as unverified, not assumed).

## Documents valid

This report is registered in `docs/map.yml`; `docs/README.md` was regenerated
with `python scripts/docs_map.py`, and `python scripts/docs_map.py --check`
passes on the final commit (CI run on this change is the proof).

Finding recorded while running the check: five documents already on `main`
were missing from the map — three Sprint 1 evidence files under `docs/evals/`
(landed with PR #308) and the two HEAMS stewardship documents (landed with
PR #436). They are registered in `docs/map.yml` in this same change, with
titles taken from the documents themselves, so the check passes on the whole
tree rather than only on this report's entry.
