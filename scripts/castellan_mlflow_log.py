#!/usr/bin/env python3
"""Log a finished Castellan benchmark results file to the Castellan-only MLflow (#401).

Shared by scripts/proto_bench.py and scripts/proto_bench_paired.py.
The benchmark writes its results file first; this module then reads that file
and logs it through the MLflow HTTP server (never straight into SQLite):

- one run with summary metrics, parameters (code commit, dataset SHA-256,
  settings) and tags (kind, mode, verdict, results SHA-256);
- the results file itself, byte for byte;
- one per-question table per arm (tables/<arm>_per_question.json in the
  MLflow table format, which the UI renders as a table);
- for paired results, the paired verdict (exact matches / total).

Only ids, hashes, scores, statuses and timings are logged. A results file that
carries raw text fields (question, answer, content, embedding, owner, ...) is
refused.

Standard library only, so --no-mlflow keeps working with no MLflow installed.
Every write is read back and compared. In qualification mode any write or
read-back failure raises MLflowLogError (callers exit non-zero);
otherwise it is reported as a warning.

Latency is never measured here: the benchmark records per-question timings
before the results file is written, and logging happens after that.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import signal
import stat
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DEFAULT_TRACKING_URI = "http://127.0.0.1:5001"
OFFICIAL_EXPERIMENT = "castellan-benchmarks"
ATTEMPT_TAG = "attempt_status"
EVIDENCE_TAG = "release_evidence"
EXPLORATORY_EXPERIMENT = "castellan-benchmarks-exploratory"
FORBIDDEN_TARGET_PORTS = {5000}

# Keys that would carry raw dataset text, model answers, embeddings or owner ids.
FORBIDDEN_KEYS = {
    "question", "questions", "answer", "answers", "content", "text", "haystack_sessions",
    "haystack_session_ids", "embeddings", "owner", "owner_id", "owner_map",
    "agent_identity", "rendered_evidence", "block", "snippet", "snippets", "question_text",
    "answer_text",
}

PAIRED_ARMS = ("legacy", "core")


class MLflowLogError(RuntimeError):
    """An MLflow write or read-back failed."""


class _Client:
    def __init__(self, base_uri: str, timeout: float = 15.0):
        self.base_uri = base_uri.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, data: Any = None, raw: bytes | None = None,
                 ctype: str = "application/json") -> bytes:
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        req = urllib.request.Request(self.base_uri + path, data=body, method=method,
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            raise MLflowLogError(f"{method} {path}: HTTP {e.code}") from e
        except (urllib.error.URLError, OSError) as e:
            raise MLflowLogError(f"{method} {path}: {e}") from e

    def get(self, endpoint: str, **params: Any) -> dict:
        return json.loads(self._request("GET", f"/api/2.0/mlflow/{endpoint}?{urllib.parse.urlencode(params)}"))

    def post(self, endpoint: str, data: dict) -> dict:
        return json.loads(self._request("POST", f"/api/2.0/mlflow/{endpoint}", data))

    def upload(self, experiment_id: str, run_id: str, path: str, data: bytes) -> None:
        self._request("PUT",
                      f"/api/2.0/mlflow-artifacts/artifacts/{experiment_id}/{run_id}/artifacts/"
                      f"{urllib.parse.quote(path)}",
                      raw=data, ctype="application/octet-stream")

    def download(self, run_id: str, path: str) -> bytes:
        return self._request("GET", "/get-artifact?" + urllib.parse.urlencode({"path": path, "run_uuid": run_id}))


def resolve_tracking_uri(uri: str | None = None) -> str:
    return uri or os.environ.get("CASTELLAN_MLFLOW_URI") or DEFAULT_TRACKING_URI


def _check_target(uri: str) -> None:
    if urllib.parse.urlparse(uri).port in FORBIDDEN_TARGET_PORTS:
        raise MLflowLogError(f"refusing to log to {uri}: port 5000 is Tokyo Eye's MLflow, not Castellan's")


def find_forbidden_keys(obj: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                found.append(f"{path}.{k}")
            found.extend(find_forbidden_keys(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(find_forbidden_keys(v, f"{path}[{i}]"))
    return found


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def detect_kind(doc: dict) -> str:
    results = doc.get("results")
    if not isinstance(results, list) or not results:
        raise MLflowLogError("results file has no non-empty 'results' list")
    first = results[0]
    if all(arm in first for arm in PAIRED_ARMS) and "meta" in doc:
        return "paired"
    if "summary" in doc:
        return "proto"
    raise MLflowLogError("unrecognized results file format")


def _arm_summary(records: list[dict], arm: str | None) -> dict[str, float]:
    def metrics(r: dict) -> dict:
        return r[arm]["metrics"] if arm else r

    def latency(r: dict) -> float:
        return r[arm]["latency_ms"] if arm else r["latency_ms"]

    out: dict[str, float] = {"questions": float(len(records))}
    for key, name in (("recall_at_k", "mean_recall_at_8"), ("ndcg_at_k", "mean_ndcg_at_8"), ("mrr", "mean_mrr")):
        vals = [metrics(r)[key] for r in records if _num(metrics(r).get(key))]
        mean = _mean(vals)
        if mean is not None:
            out[name] = mean
            out[name.replace("mean_", "") + "_n"] = float(len(vals))
    window = [metrics(r)["window_hit"] for r in records if isinstance(metrics(r).get("window_hit"), bool)]
    if window:
        out["window_hit_rate"] = sum(window) / len(window)
        out["window_hit_n"] = float(len(window))
    lats = [latency(r) for r in records if _num(latency(r))]
    if lats:
        out["latency_p50_ms"] = statistics.median(lats)
        out["latency_p95_ms"] = sorted(lats)[int(len(lats) * 0.95)]
    return out


def _paired_rows(records: list[dict], arm: str) -> list[dict]:
    rows = []
    for r in records:
        a = r[arm]
        row = {
            "question_id": r["question_id"],
            "question_type": r.get("question_type"),
            "valid": r.get("valid"),
            "exact_match": bool(r.get("valid") and all(r.get("match", {}).values())),
            "rendered_sha256": a.get("sha256"),
            "ordered_ids": json.dumps(a.get("ordered_ids", [])),
            "status": a.get("status"),
            "route": a.get("route"),
            "recall_count": a.get("recall_count"),
            "all_refs_owner_resolved": a.get("all_refs_owner_resolved"),
            "latency_ms": a.get("latency_ms"),
        }
        for key in ("recall_at_k", "ndcg_at_k", "mrr", "window_hit"):
            row[key] = a.get("metrics", {}).get(key)
        rows.append(row)
    return rows


def _proto_rows(records: list[dict]) -> list[dict]:
    rows = []
    for r in records:
        rows.append({
            "question_id": r["question_id"],
            "question_type": r.get("question_type"),
            "turn_ids_retrieved": json.dumps(r.get("turn_ids_retrieved", [])),
            "recall_at_k": r.get("recall_at_k"),
            "ndcg_at_k": r.get("ndcg_at_k"),
            "mrr": r.get("mrr"),
            "window_hit": r.get("window_hit"),
            "latency_ms": r.get("latency_ms"),
        })
    return rows


def table_json(rows: list[dict]) -> bytes:
    """MLflow table format (pandas orient='split' without the index)."""
    columns: list[str] = []
    for row in rows:
        for k in row:
            if k not in columns:
                columns.append(k)
    data = [[row.get(c) for c in columns] for row in rows]
    return json.dumps({"columns": columns, "data": data}).encode()


def build_payload(doc: dict, raw: bytes, *, kind_override: str | None = None,
                  dataset_sha256: str | None = None, git_commit: str | None = None,
                  replay_of: str | None = None) -> dict:
    """Turn a results document into run name, params, metrics, tags and artifacts."""
    kind = detect_kind(doc)
    results_sha = hashlib.sha256(raw).hexdigest()
    params: dict[str, Any] = {"results_sha256": results_sha, "benchmark_kind": kind}
    metrics: dict[str, float] = {}
    tags: dict[str, str] = {"benchmark_kind": kind, "results_sha256": results_sha}
    tables: dict[str, bytes] = {}
    records = doc["results"]

    if kind == "paired":
        meta = doc["meta"]
        mode = meta.get("mode", "unknown")
        commit = meta.get("candidate_sha")
        exact = sum(1 for r in records if r.get("valid") and all(r.get("match", {}).values()))
        metrics["paired_exact_matches"] = float(exact)
        metrics["paired_total"] = float(len(records))
        for arm in PAIRED_ARMS:
            for k, v in _arm_summary(records, arm).items():
                metrics[f"{arm}_{k}"] = v
            tables[f"tables/{arm}_per_question.json"] = table_json(_paired_rows(records, arm))
        params.update({
            "dataset_sha256": meta.get("dataset_sha256"),
            "checkpoint_sha256": meta.get("checkpoint_sha256"),
            "embedding": meta.get("embedding"),
            "mode": mode,
            "paid_calls": meta.get("paid_calls"),
            "database": meta.get("database"),
            "accepted_reference_sha": meta.get("accepted_reference_sha"),
            "embedding_model_id": meta.get("embedding_model_id"),
            "embedding_model_revision": meta.get("embedding_model_revision"),
        })
        for k, v in (meta.get("settings") or {}).items():
            params[f"setting_{k}"] = json.dumps(v) if isinstance(v, (list, dict)) else v
        tags["paired_verdict"] = f"{exact}/{len(records)} exact pairs"
        tags["arms"] = " | ".join(meta.get("arms", []))
        run_name = f"paired-{mode}-{(commit or 'unknown')[:8]}"
        exploratory = mode not in ("full", "canary")
    else:
        mode = doc.get("run_flavor", "unknown")
        commit = doc.get("git_commit")
        summary = doc.get("summary", {})
        for k, v in summary.items():
            if not _num(v):
                continue
            if k.startswith("projected_"):
                metrics["projection_not_measured_" + k[len("projected_"):]] = v
            else:
                metrics[k] = v
        for k, v in _arm_summary(records, None).items():
            metrics.setdefault(f"rows_{k}", v)
        tables["tables/legacy_per_question.json"] = table_json(_proto_rows(records))
        params.update({
            "engine": doc.get("engine"),
            "mode": mode,
            "questions_count": doc.get("questions_count", len(records)),
            "git_branch": doc.get("git_branch"),
        })
        if dataset_sha256:
            params["dataset_sha256"] = dataset_sha256
        if any(k.startswith("projection_not_measured_") for k in metrics):
            tags["projection_note"] = ("projection_not_measured_* values are calibrated estimates, "
                                       "not measurements; no reader or judge model was run.")
        if "verdict" in summary:
            tags["verdict"] = str(summary["verdict"])
        run_name = f"proto-{mode}-{(commit or 'unknown')[:8]}"
        exploratory = mode not in ("full", "canary")

    commit = git_commit or commit
    if commit:
        params["git_commit"] = commit
        tags["git_commit"] = commit
    tags["mode"] = str(mode)
    tags["latency_note"] = ("warm prefetch timings recorded by the benchmark before logging; "
                            "p50 = median, p95 = sorted[int(n*0.95)]")
    if replay_of:
        tags["replay"] = "true"
        tags["replay_of"] = replay_of
        tags["replay_note"] = "Logged by replaying a saved results file; the benchmark itself was not re-run."
        run_name = "replay-" + run_name
    if kind_override:
        exploratory = kind_override == "exploratory"
    tags["run_class"] = "exploratory" if exploratory else "benchmark"
    artifacts = {"results.json": raw, **tables}
    return {
        "kind": kind,
        "run_name": run_name,
        "params": {k: v for k, v in params.items() if v is not None},
        "metrics": metrics,
        "tags": tags,
        "artifacts": artifacts,
        "exploratory": exploratory,
    }


def _log(client: _Client, payload: dict, experiment: str) -> dict:
    try:
        experiment_id = client.get("experiments/get-by-name", experiment_name=experiment)["experiment"]["experiment_id"]
    except MLflowLogError as e:
        if "HTTP 404" not in str(e):
            raise
        experiment_id = client.post("experiments/create", {"name": experiment})["experiment_id"]
    now = int(time.time() * 1000)
    tags = dict(payload["tags"])
    tags["mlflow.runName"] = payload["run_name"]
    run = client.post("runs/create", {
        "experiment_id": experiment_id,
        "start_time": now,
        "run_name": payload["run_name"],
        "tags": [{"key": k, "value": str(v)} for k, v in tags.items()],
    })["run"]["info"]
    run_id = run["run_id"]
    client.post("runs/log-batch", {
        "run_id": run_id,
        "params": [{"key": k, "value": str(v)} for k, v in payload["params"].items()],
        "metrics": [{"key": k, "value": float(v), "timestamp": now, "step": 0}
                    for k, v in payload["metrics"].items()],
    })
    for path, data in payload["artifacts"].items():
        client.upload(experiment_id, run_id, path, data)
    client.post("runs/update", {"run_id": run_id, "status": "FINISHED", "end_time": int(time.time() * 1000)})

    # Read back and compare.
    stored = client.get("runs/get", run_id=run_id)["run"]
    got_metrics = {m["key"]: m["value"] for m in stored["data"].get("metrics", [])}
    for k, v in payload["metrics"].items():
        if k not in got_metrics or abs(got_metrics[k] - float(v)) > 1e-12 * max(1.0, abs(float(v))):
            raise MLflowLogError(f"read-back mismatch for metric {k}")
    got_params = {p["key"]: p["value"] for p in stored["data"].get("params", [])}
    for k, v in payload["params"].items():
        if got_params.get(k) != str(v):
            raise MLflowLogError(f"read-back mismatch for param {k}")
    got_tags = {t["key"]: t["value"] for t in stored["data"].get("tags", [])}
    for k, v in tags.items():
        if got_tags.get(k) != str(v):
            raise MLflowLogError(f"read-back mismatch for tag {k}")
    for path, data in payload["artifacts"].items():
        if client.download(run_id, path) != data:
            raise MLflowLogError(f"read-back mismatch for artifact {path}")
    if stored["info"].get("status") != "FINISHED":
        raise MLflowLogError(f"read-back: run status is {stored['info'].get('status')!r}, not FINISHED")
    return {"run_id": run_id, "experiment_id": experiment_id, "experiment": experiment,
            "url": f"{client.base_uri}/#/experiments/{experiment_id}/runs/{run_id}"}


def log_results_file(results_path: str | Path, *, tracking_uri: str | None = None,
                     experiment: str | None = None, qualification: bool = False,
                     run_class: str | None = None, dataset_sha256: str | None = None,
                     git_commit: str | None = None, replay_of: str | None = None,
                     extra_tags: dict[str, str] | None = None) -> dict | None:
    """Log a written results file as a new run. Returns run info.

    Any failure to write or read back the evidence raises MLflowLogError, with or without
    qualification. qualification is kept so existing commands still work.
    """
    try:
        path = Path(results_path)
        raw = path.read_bytes()
        doc = json.loads(raw)
        forbidden = find_forbidden_keys(doc)
        if forbidden:
            raise MLflowLogError(f"results file carries fields that must not be logged: {forbidden[:5]}")
        uri = resolve_tracking_uri(tracking_uri)
        _check_target(uri)
        payload = build_payload(doc, raw, kind_override=run_class, dataset_sha256=dataset_sha256,
                                git_commit=git_commit, replay_of=replay_of)
        if extra_tags:
            payload["tags"].update({k: str(v) for k, v in extra_tags.items()})
        # The standalone logger only re-logs a saved file; it did not run the benchmark.
        # Mark it so it can never serve as release evidence or back a champion.
        payload["tags"].update({"logged_by": "standalone_logger", "replay": "true",
                               EVIDENCE_TAG: "false"})
        exp = experiment or (EXPLORATORY_EXPERIMENT if payload["exploratory"] else OFFICIAL_EXPERIMENT)
        info = _log(_Client(uri), payload, exp)
        info["metrics"] = payload["metrics"]
        print(f"MLflow run logged and verified: {info['url']}")
        return info
    except Exception as e:  # any failure to write or verify evidence fails the caller
        message = f"MLflow logging failed for {results_path}: {type(e).__name__}: {e}"
        raise MLflowLogError(message) from e


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", type=Path, help="results JSON written by a benchmark script")
    parser.add_argument("--tracking-uri", default=None,
                        help=f"default {DEFAULT_TRACKING_URI} or $CASTELLAN_MLFLOW_URI")
    parser.add_argument("--experiment", default=None)
    parser.add_argument("--qualification", action="store_true",
                        help="accepted for compatibility; any MLflow write or read-back failure "
                             "exits non-zero anyway")
    parser.add_argument("--run-class", choices=["benchmark", "exploratory"], default=None)
    parser.add_argument("--dataset-sha256", default=None,
                        help="dataset SHA-256 when the results file does not carry it")
    parser.add_argument("--git-commit", default=None)
    parser.add_argument("--replay-of", default=None, help="mark the run as a replay of a saved results file")
    args = parser.parse_args(argv)
    try:
        info = log_results_file(args.results, tracking_uri=args.tracking_uri, experiment=args.experiment,
                                qualification=args.qualification, run_class=args.run_class,
                                dataset_sha256=args.dataset_sha256, git_commit=args.git_commit,
                                replay_of=args.replay_of)
    except MLflowLogError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 3
    if info is None:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())


# --- Attempts: record every benchmark attempt before work starts -------------------------
#
# docs/specs/fragments/CASTELLAN-EVALUATION.md: "Every attempt is recorded, including
# failures, and read back before it counts." A benchmark creates its MLflow run (status
# RUNNING, tag attempt_status=started) before doing any work, logs its results into that
# same run, and marks it FAILED on an exception, Ctrl-C or a catchable termination signal.
# A kill that cannot be caught leaves the run RUNNING with attempt_status=started, which is
# visibly unfinished. Failure records hold only the exception class, the stage, and a
# SHA-256 of the traceback; never the exception message, which could carry secrets or
# dataset text.



class AttemptTerminated(BaseException):
    """Raised in the main thread when SIGTERM, SIGHUP or SIGQUIT arrives."""

    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


def safe_failure_summary(exc: BaseException, stage: str) -> dict[str, str]:
    """Exception class, stage and traceback hash. No message text."""
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    kind = type(exc).__name__
    if isinstance(exc, AttemptTerminated):
        kind = f"signal:{signal.Signals(exc.signum).name}"
    return {"failure_class": kind[:100], "failure_stage": str(stage)[:100],
            "failure_traceback_sha256": hashlib.sha256(tb.encode("utf-8", "replace")).hexdigest()}


FULL_PAIRED_QUESTIONS = 500
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")


def paired_content_problem(doc: dict, attempt_commit: str | None) -> str | None:
    """Why a paired results document is not the full 500-question release benchmark; None if it is.

    Requires mode "full", exactly 500 records with 500 distinct question ids, every record
    valid with every match field true, and meta.candidate_sha equal to the attempt's commit.
    """
    meta = doc.get("meta") or {}
    if meta.get("mode") != "full":
        return f"results mode is {meta.get('mode')!r}, not 'full'"
    records = doc.get("results")
    if not isinstance(records, list) or len(records) != FULL_PAIRED_QUESTIONS:
        n = len(records) if isinstance(records, list) else 0
        return f"results hold {n} records, not {FULL_PAIRED_QUESTIONS}"
    ids = [r.get("question_id") for r in records if isinstance(r, dict)]
    if len(ids) != FULL_PAIRED_QUESTIONS or any(not isinstance(i, str) or not i for i in ids):
        return "some records have no question id"
    if len(set(ids)) != FULL_PAIRED_QUESTIONS:
        return f"results hold {len(set(ids))} distinct questions, not {FULL_PAIRED_QUESTIONS}"
    good = 0
    for r in records:
        match = r.get("match")
        if r.get("valid") is True and isinstance(match, dict) and match and all(v is True for v in match.values()):
            good += 1
    if good != FULL_PAIRED_QUESTIONS:
        return f"only {good} of {FULL_PAIRED_QUESTIONS} questions are valid and matching"
    candidate = meta.get("candidate_sha")
    if not isinstance(candidate, str) or not _FULL_SHA_RE.fullmatch(candidate):
        return "results carry no full candidate commit"
    if not isinstance(attempt_commit, str) or not _FULL_SHA_RE.fullmatch(attempt_commit):
        return "attempt has no full commit to compare with the results"
    if candidate != attempt_commit:
        return "results candidate commit does not match the attempt commit"
    return None


EVIDENCE_KEY_ENV = "CASTELLAN_EVIDENCE_KEY_FILE"
DEFAULT_EVIDENCE_KEY = Path.home() / "castellan-mlflow" / "evidence.key"
SIGNATURE_TAG = "evidence_hmac_sha256"


class EvidenceKeyError(MLflowLogError):
    """The evidence signing key is missing or unusable."""


def evidence_key_path() -> Path:
    override = os.environ.get(EVIDENCE_KEY_ENV)
    return Path(override).expanduser() if override else DEFAULT_EVIDENCE_KEY


def load_evidence_key() -> bytes:
    """Read the evidence signing key. Never returns or logs the key anywhere else."""
    path = evidence_key_path()
    hint = (f"create it with: (umask 077; python3 -c 'import secrets,pathlib; "
            f"pathlib.Path(\"{path}\").write_bytes(secrets.token_bytes(32))')")
    try:
        st = path.stat()
    except OSError:
        raise EvidenceKeyError(f"evidence key not found at {path}; release evidence cannot be signed. "
                               f"To {hint}") from None
    if not stat.S_ISREG(st.st_mode):
        raise EvidenceKeyError(f"evidence key {path} is not a regular file")
    if st.st_mode & 0o077:
        raise EvidenceKeyError(f"evidence key {path} is readable by group or others; run chmod 600 on it")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise EvidenceKeyError(f"evidence key {path} is not owned by the current user")
    key = path.read_bytes()
    if len(key) < 32:
        raise EvidenceKeyError(f"evidence key {path} is shorter than 32 bytes")
    return key


def evidence_signature(key: bytes, run_id: str, results_sha256: str, attempt_commit: str,
                       candidate_sha: str) -> str:
    msg = "\n".join(["castellan-evidence-v1", run_id, results_sha256, attempt_commit,
                     candidate_sha]).encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


class Attempt:
    """One benchmark attempt, recorded as exactly one MLflow run."""

    def __init__(self, *, benchmark: str, mode: str, tracking_uri: str | None = None,
                 experiment: str | None = None, git_commit: str | None = None):
        self.benchmark = benchmark
        self.mode = mode
        self.uri = resolve_tracking_uri(tracking_uri)
        self.experiment = experiment
        self.git_commit = git_commit
        self.attempt_id = uuid.uuid4().hex
        self.stage = "benchmark"
        self.run_id: str | None = None
        self.experiment_id: str | None = None
        self.closed = False
        self._evidence_written = False
        self.client: _Client | None = None

    def _set_tags(self, tags: dict[str, str]) -> None:
        assert self.client is not None and self.run_id is not None
        for k, v in tags.items():
            self.client.post("runs/set-tag", {"run_id": self.run_id, "key": k, "value": str(v)})

    def _read(self) -> dict:
        assert self.client is not None and self.run_id is not None
        return self.client.get("runs/get", run_id=self.run_id)["run"]

    @property
    def url(self) -> str:
        return f"{self.uri.rstrip('/')}/#/experiments/{self.experiment_id}/runs/{self.run_id}"

    def start(self) -> "Attempt":
        """Create the RUNNING run and read it back. Raises MLflowLogError if that fails."""
        try:
            _check_target(self.uri)
            self.client = _Client(self.uri)
            exploratory = self.mode not in ("full", "canary")
            exp = self.experiment or (EXPLORATORY_EXPERIMENT if exploratory else OFFICIAL_EXPERIMENT)
            try:
                self.experiment_id = self.client.get(
                    "experiments/get-by-name", experiment_name=exp)["experiment"]["experiment_id"]
            except MLflowLogError as e:
                if "HTTP 404" not in str(e):
                    raise
                self.experiment_id = self.client.post("experiments/create", {"name": exp})["experiment_id"]
            name = f"{self.benchmark}-{self.mode}-{(self.git_commit or 'unknown')[:8]}-attempt"
            tags = {
                "mlflow.runName": name,
                ATTEMPT_TAG: "started",
                "attempt_id": self.attempt_id,
                "attempt_benchmark": self.benchmark,
                "mode": self.mode,
                EVIDENCE_TAG: "false",
            }
            if self.git_commit:
                tags["git_commit"] = self.git_commit
            run = self.client.post("runs/create", {
                "experiment_id": self.experiment_id,
                "start_time": int(time.time() * 1000),
                "run_name": name,
                "tags": [{"key": k, "value": v} for k, v in tags.items()],
            })["run"]["info"]
            self.run_id = run["run_id"]
            stored = self._read()
            got = {t["key"]: t["value"] for t in stored["data"].get("tags", [])}
            if stored["info"].get("status") != "RUNNING" or got.get("attempt_id") != self.attempt_id:
                raise MLflowLogError("read-back: started attempt was not recorded as RUNNING")
        except MLflowLogError:
            raise
        except Exception as e:
            raise MLflowLogError(
                f"could not record the benchmark attempt: {type(e).__name__}: {e}") from e
        print(f"MLflow attempt recorded: {self.url}")
        return self

    def complete(self, results_path: str | Path, *, dataset_sha256: str | None = None,
                 git_commit: str | None = None, benchmark_ok: bool = True,
                 extra_tags: dict[str, str] | None = None) -> dict:
        """Log and verify results while RUNNING, then finalize as FINISHED and re-verify."""
        self.stage = "logging"
        assert self.client is not None and self.run_id is not None
        path = Path(results_path)
        try:
            raw = path.read_bytes()
            doc = json.loads(raw)
            forbidden = find_forbidden_keys(doc)
            if forbidden:
                raise MLflowLogError(
                    f"results file carries fields that must not be logged: {forbidden[:5]}")
            payload = build_payload(doc, raw, dataset_sha256=dataset_sha256,
                                    git_commit=git_commit or self.git_commit)
            if extra_tags:
                payload["tags"].update({k: str(v) for k, v in extra_tags.items()})
            # Only a passing full 500-question paired benchmark can be release evidence.
            # Legacy-engine proto runs (judged by projection) and 30-question canaries are
            # logged for tracking/pre-checks with release_evidence=false.
            attempt_commit = git_commit or self.git_commit
            content_problem = (paired_content_problem(doc, attempt_commit)
                               if payload["tags"].get("benchmark_kind") == "paired"
                               else "not a paired benchmark")
            evidence = (
                payload["tags"].get("benchmark_kind") == "paired"
                and payload["tags"].get("mode") == "full"
                and bool(benchmark_ok)
                and not payload["exploratory"]
                and content_problem is None
            )
            candidate = (doc.get("meta") or {}).get("candidate_sha") if isinstance(doc.get("meta"), dict) else None
            # Phase 1: write all params, metrics, artifacts and content tags while the run
            # is still RUNNING with attempt_status=verifying and release_evidence=false.
            # If any write or read-back fails, the run cannot become acceptable evidence
            # even if fail() is also unable to reach MLflow.
            phase1_tags = {
                **payload["tags"],
                "attempt_id": self.attempt_id,
                "attempt_benchmark": self.benchmark,
                "benchmark_ok": "true" if benchmark_ok else "false",
                "attempt_git_commit": str(attempt_commit or ""),
                "results_candidate_sha": str(candidate or ""),
                "evidence_content_check": "passed" if content_problem is None else "failed",
                ATTEMPT_TAG: "verifying",
                EVIDENCE_TAG: "false",
                "mlflow.runName": payload["run_name"],
            }
            now = int(time.time() * 1000)
            self.client.post("runs/log-batch", {
                "run_id": self.run_id,
                "params": [{"key": k, "value": str(v)} for k, v in payload["params"].items()],
                "metrics": [{"key": k, "value": float(v), "timestamp": now, "step": 0}
                            for k, v in payload["metrics"].items()],
            })
            for art_path, data in payload["artifacts"].items():
                self.client.upload(self.experiment_id, self.run_id, art_path, data)
            self._set_tags(phase1_tags)

            # Read back and verify every metric, param, tag and artifact BEFORE FINISHED.
            stored = self._read()
            if stored["info"].get("status") != "RUNNING":
                raise MLflowLogError("read-back: run status changed before verification completed")
            got_metrics = {m["key"]: m["value"] for m in stored["data"].get("metrics", [])}
            for k, v in payload["metrics"].items():
                if k not in got_metrics or abs(got_metrics[k] - float(v)) > 1e-12 * max(1.0, abs(float(v))):
                    raise MLflowLogError(f"read-back mismatch for metric {k}")
            got_params = {p["key"]: p["value"] for p in stored["data"].get("params", [])}
            for k, v in payload["params"].items():
                if got_params.get(k) != str(v):
                    raise MLflowLogError(f"read-back mismatch for param {k}")
            got_tags = {t["key"]: t["value"] for t in stored["data"].get("tags", [])}
            for k, v in phase1_tags.items():
                if got_tags.get(k) != str(v):
                    raise MLflowLogError(f"read-back mismatch for tag {k}")
            for art_path, data in payload["artifacts"].items():
                if self.client.download(self.run_id, art_path) != data:
                    raise MLflowLogError(f"read-back mismatch for artifact {art_path}")

            # Phase 2: all contents are verified; transition to FINISHED, then flip
            # attempt_status=completed and (last) release_evidence=true, and re-verify.
            signature = None
            if evidence:
                # Sign before anything becomes FINISHED or release_evidence=true. A missing or
                # unusable key fails the attempt, so unsigned release evidence is never written.
                key = load_evidence_key()
                signature = evidence_signature(
                    key, self.run_id, hashlib.sha256(raw).hexdigest(), str(attempt_commit),
                    str(candidate or ""))
            self.stage = "finalizing"
            self.client.post("runs/update", {"run_id": self.run_id, "status": "FINISHED",
                                             "end_time": int(time.time() * 1000)})
            stored = self._read()
            if stored["info"].get("status") != "FINISHED":
                raise MLflowLogError("read-back: run status is not FINISHED")
            self._set_tags({ATTEMPT_TAG: "completed"})
            if evidence:
                self._set_tags({SIGNATURE_TAG: signature})
                self._set_tags({EVIDENCE_TAG: "true"})
                self._evidence_written = True
            final_tags = {**phase1_tags, ATTEMPT_TAG: "completed",
                          EVIDENCE_TAG: "true" if evidence else "false"}
            if evidence:
                final_tags[SIGNATURE_TAG] = signature
            stored = self._read()
            if stored["info"].get("status") != "FINISHED":
                raise MLflowLogError("read-back: run status is not FINISHED")
            got_tags = {t["key"]: t["value"] for t in stored["data"].get("tags", [])}
            for k, v in final_tags.items():
                if got_tags.get(k) != str(v):
                    raise MLflowLogError(f"read-back mismatch for tag {k}")
        except MLflowLogError:
            raise
        except Exception as e:
            raise MLflowLogError(f"MLflow logging failed for {path}: {type(e).__name__}: {e}") from e
        self.closed = True
        print(f"MLflow run logged and verified: {self.url}")
        return {"run_id": self.run_id, "experiment_id": self.experiment_id, "url": self.url,
                "metrics": payload["metrics"], "release_evidence": evidence}

    def fail(self, exc: BaseException) -> bool:
        """Mark this attempt FAILED with a safe summary. True if recorded and read back."""
        if self.closed or self.run_id is None or self.client is None:
            return False
        summary = safe_failure_summary(exc, self.stage)
        try:
            self._set_tags({**summary, ATTEMPT_TAG: "failed", EVIDENCE_TAG: "false"})
            self.client.post("runs/update", {"run_id": self.run_id, "status": "FAILED",
                                             "end_time": int(time.time() * 1000)})
            stored = self._read()
            got = {t["key"]: t["value"] for t in stored["data"].get("tags", [])}
            ok = stored["info"].get("status") == "FAILED" and got.get(ATTEMPT_TAG) == "failed"
        except Exception:
            ok = False
        self.closed = True
        if ok:
            print(f"MLflow attempt marked FAILED ({summary['failure_class']} in "
                  f"{summary['failure_stage']}): {self.url}", file=sys.stderr)
        elif self._evidence_written:
            print("ERROR: could not mark the MLflow attempt failed after final read-back failure; "
                  f"inspect before trusting: {self.url}", file=sys.stderr)
        else:
            print("ERROR: could not mark the MLflow attempt failed; it stays visibly unfinished: "
                  f"{self.url}", file=sys.stderr)
        return ok


@contextlib.contextmanager
def termination_signals():
    """Turn SIGTERM, SIGHUP and SIGQUIT into AttemptTerminated while inside the block."""
    previous = {}

    def handler(signum, frame):
        raise AttemptTerminated(signum)

    for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):
            pass
    try:
        yield
    finally:
        for sig, old in previous.items():
            try:
                signal.signal(sig, old)
            except (ValueError, OSError):
                pass


@contextlib.contextmanager
def recorded_attempt(*, benchmark: str, mode: str, enabled: bool = True,
                     tracking_uri: str | None = None, experiment: str | None = None,
                     git_commit: str | None = None):
    """Record an attempt before the body runs; mark it failed if the body raises.

    With enabled=False (--no-mlflow) nothing is recorded and the caller must treat the
    result as not release evidence.
    """
    if not enabled:
        yield None
        return
    attempt = Attempt(benchmark=benchmark, mode=mode, tracking_uri=tracking_uri,
                      experiment=experiment, git_commit=git_commit).start()
    with termination_signals():
        try:
            yield attempt
        except BaseException as exc:
            if isinstance(exc, SystemExit) and exc.code in (0, None):
                if not attempt.closed:
                    err = MLflowLogError(
                        "benchmark exited with status 0 without completing its MLflow attempt")
                    attempt.fail(err)
                    raise err from exc
                raise
            attempt.fail(exc)
            raise
        if not attempt.closed:
            err = MLflowLogError("benchmark returned without completing its MLflow attempt")
            attempt.fail(err)
            raise err


def mark_not_release_evidence(results_path: str | Path) -> Path:
    """Write a sidecar stating that a --no-mlflow result is not release evidence."""
    path = Path(results_path)
    side = path.with_name(path.name + ".not-release-evidence.txt")
    side.write_text("This benchmark result was produced with --no-mlflow. Nothing was recorded in "
                    "MLflow, so it is not release evidence.\n")
    print(f"WARNING: --no-mlflow: nothing recorded in MLflow; not release evidence ({side})",
          file=sys.stderr)
    return side
