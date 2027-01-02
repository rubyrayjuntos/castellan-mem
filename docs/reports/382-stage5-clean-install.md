# Issue 382 Stage 5: standalone clean-install restart proof

## Scope and verdict

The local core-only wheel proof passed. No core, adapter, packaging, schema,
or memory algorithm fix was needed. This stage adds a regression proof and
connects it to the existing mandatory `wheel (clean venv)` CI job through
`scripts/ci_wheel_install.py`; no workflow/check is removed or weakened.

Authority: [Stage 5 brief](https://github.com/rubyrayjuntos/castellan-mem/issues/382#issuecomment-8206154389).
Supporting evidence for BETA-03 and MVP-AC-03/10 only; no release criterion is
changed to Met, no embedding/semantic-quality claim, and no issue closure.
Independent reviewer reproduction and later release/TestPyPI work remain
outside this stage. No benchmark was run.

## Publish-path preflight

Before implementation, the checkout was clean on `main`, with HEAD and
origin/main both `8e4e4ed360ed9b666c685ac1a1e4f785ea125389`. The checked-in
AGENTS.md Bot identity section permits signed owner-account publication.
`gh api user` resolved to `rubyrayjuntos`; the repository API resolved the
renamed `rubyrayjuntos/castellan-mem` repository with push permission. Ray
explicitly authorized the branch push and signed PR, not a merge.

## Reproduction and isolation

Run `python scripts/ci_wheel_install.py` from the checkout with Docker available.
The existing harness stages/builds the core outside the checkout, creates a
fresh venv, installs only the core wheel and its declared dependencies there,
and runs `pip check`. Before installing the adapter into a separate venv, it
copies `scripts/prove_castellan_clean_install.py` outside the checkout and
runs it using the core venv's Python with `-I`, an external working directory,
no PYTHONPATH and a disposable HOME with no `.hermes` state. The proof checks
installed distributions, actual failed adapter imports and the installed core
location in the parent and both worker processes. It logs the complete wheel
file listing and SHA-256. The adapter package is never installed in this venv.

The proof builds a uniquely named Docker image from the installed core wheel's
bundled Dockerfile, then starts a unique loopback container and volume with
only the PostgreSQL system database. It invokes the actual installed
`castellan-mem db create`, `upgrade`, and `check` console commands unchanged,
with database `castellan_clean_eval` on allowlisted port 5474 (5473 is the
only alternative). This uses the brief's create route, not a patched CLI,
repository migration script, Hermes installer or shared database. Credentials
are generated in memory, passed through the environment and never logged.

The save process exits after authorized open/remember/close. A new process
opens a new pool/connection and recalls the same record; the parent asserts
different PIDs, the identical stable reference and byte-identical text. The
finally block removes only the newly named container, volume and image, then
verifies all three absent. The live Hermes install and ports 5450/5452/5461
are not used. Runtime open/schema verification code is unchanged.

## Local artifacts

[proof.jsonl](../evals/stage5-core-clean-install/proof.jsonl) contains the
actual wheel manifest (99 files, `castellan_mem` present, no
`hermes_librarian`), installed distribution lists, import location, successful
CLI output, save/recall text and references, distinct PIDs and verified cleanup.
It is extracted from the first local clean-venv run's stdout, not generated
success data. Its wheel provenance is explicitly the working Stage 5 tree
based on `8e4e4ed3`, `dirty: true`, before committing this proof. It is not
represented as a final-head artifact. The final-head PR CI run builds/tests
new artifacts and logs the full same evidence; its run URL and exact SHA are
recorded on the PR. Tested wheels are retained by the existing CI artifact
upload only after the proof and adapter smoke both pass.

[red.log](../evals/stage5-core-clean-install/red.log) shows the new wiring
assertion failing against the old gate (`0` restart proofs instead of `1`).
[green.log](../evals/stage5-core-clean-install/green.log) shows all six
`tests/test_ci_wheel_install.py` cases passing after wiring, including
fail-closed artifact publication for either smoke or restart-proof failure.
The fake runner is used only for command sequencing/failure propagation;
the actual restart acceptance proof uses the real installed wheel and real
PostgreSQL/AGE/pgvector. The fixed non-private umbrella note is synthetic
because this is a deterministic durability regression, not retrieval-quality
evaluation. A multi-process database restart test is the justified alternative
to a pure Hypothesis property here.

The local success events include `create/upgrade/check: complete`,
`save: durable`, `recall: ok`, `restart_round_trip: PASS`, and
`cleanup_verified` with container/volume/image absent. Embeddings are
unconfigured (NULL vectors); this proves existing lexical recall and durable
custody, not embedding coverage or a new semantic score.

## Change surface and reversal

Only the wheel CI harness, its sequencing/failure tests, the standalone proof,
and registered evidence/index files change. Revert those additions to remove
the new gate; no database rollback or adapter change is involved. No release
status, version, tag, package publication, production cutover, or permission
contract changes are part of this PR.
