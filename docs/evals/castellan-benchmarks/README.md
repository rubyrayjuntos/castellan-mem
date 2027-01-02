# Castellan MLflow: server, history, logger, registry

Tooling for issues #381, #400, #401 and #402. The Assistant guide is `AGENTS.md` in this folder.

## Server (Castellan-only, MLflow 3.19.0)

Installed in `~/castellan-mlflow` (venv, SQLite `db/castellan_mlflow.db`, proxied artifacts in
`artifacts/`, logs in `logs/`). Bound to 127.0.0.1:5001 only, telemetry disabled, no autostart.

```bash
~/castellan-mlflow/bin/start.sh
~/castellan-mlflow/bin/status.sh
~/castellan-mlflow/bin/stop.sh
```

UI: http://127.0.0.1:5001

## Scripts

| Script | Purpose |
|---|---|
| `scripts/castellan_mlflow_history.py` | Idempotent copy of Tokyo Eye experiment 33 (read-only) plus the accepted MVP paired result into `castellan-benchmarks-history` |
| `scripts/castellan_mlflow_log.py` | Shared logger used by `scripts/proto_bench.py` and `scripts/proto_bench_paired.py`; also a CLI for replaying a saved results file |
| `scripts/castellan_mlflow_registry.py` | Register versions with lineage, register a challenger, compare, promote (needs `--confirm castellan` after Ray's yes), show |

All three use only the Python standard library and talk to MLflow over HTTP.

## Attempts and failures

Each benchmark attempt is recorded in MLflow before work starts (run `RUNNING`,
`attempt_status=started`), verified by full read-back while still `RUNNING`, and only then
finalized in the same run (`FINISHED`, `attempt_status=completed`). Crashes, returning or
exiting without completing, Ctrl-C and catchable termination signals mark the run `FAILED`; a
SIGKILL leaves it visibly `RUNNING`. Any MLflow write or read-back failure fails the benchmark
with a non-zero exit, with or without `--qualification`. Only a passing full 500-question
paired run whose file holds 500 distinct valid matching questions for the attempt's commit gets `release_evidence=true`; canaries and legacy `proto_bench.py` runs get
`release_evidence=false`. `--no-mlflow` is a development opt-out and marks the result as not
release evidence. See `AGENTS.md` in this folder for details.


## Evidence signing key

Release evidence is signed with HMAC-SHA256 so that editing MLflow alone cannot turn a run
into release evidence. The key lives outside MLflow and outside the repository, at
`~/castellan-mlflow/evidence.key` (override with `CASTELLAN_EVIDENCE_KEY_FILE`). It must be a
regular file of at least 32 bytes, owned by the current user, with no group or other
permissions (mode 0600). Never print, log, copy into MLflow, or commit it.

Create it once (does not print the key):

```bash
(umask 077; python3 -c 'import secrets,pathlib; p=pathlib.Path.home()/"castellan-mlflow"/"evidence.key"; assert not p.exists(); p.write_bytes(secrets.token_bytes(32))')
```

The benchmark signs only a run that qualifies as release evidence (a passing full paired run
with 500 distinct valid matching questions for the attempt's commit), before the run becomes
FINISHED. If the key is missing or unusable, that attempt fails with a message naming the key
path, and nothing is marked release evidence. Canaries and other non-evidence runs do not
need the key.

At registration and promotion the registry re-reads the stored `results.json`, recomputes the
metrics, params, derived tags and per-question table artifacts from it, and checks the
signature over the run id, the results SHA-256, the attempt commit and the results'
candidate commit. It does not trust `release_evidence` or any other tag on its own. If the
key is missing, the registry refuses.

Historical runs behind the registered versions (`f6481fb8`, champion 9a29df58, and
`d0725e84`, v1.8.0 baseline) are not signed. The registry instead downloads their stored
artifacts and checks them against SHA-256 values pinned in
`scripts/castellan_mlflow_registry.py`.

Rotate the key by moving the old file aside and creating a new one with the command above.
Runs signed with the old key then fail verification; they must be benchmarked again to get a
new signature. Keep the old key only if you need to explain old runs, and never restore it
into MLflow.

Limit: someone who can both edit MLflow and read the key file can forge a signature. The
signature proves the evidence was produced where the key is readable; it does not protect
against that user or against anyone who can change the registry code itself.
