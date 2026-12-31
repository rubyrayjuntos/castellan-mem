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
