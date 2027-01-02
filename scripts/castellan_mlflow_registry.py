#!/usr/bin/env python3
"""Castellan version lifecycle in the MLflow Model Registry (#401, Ray 2026-12-23).

Each Castellan version is a registered model version whose source is an MLflow
LoggedModel (model_type "castellan-code-version", no flavour, not servable).
The logged model is tied to the benchmark run, so the version has lineage to
the run, the code commit, the dataset SHA-256 and the results file.

Aliases:
  champion    the version that is the current behavioral reference
  challenger  a candidate proposed to replace the champion (none until one is registered)

Nothing here moves an alias automatically. Logging a benchmark run never
touches the registry. "promote" prints the comparison and only moves aliases
when a person passes --confirm "<registered model name>".

Standard library only; talks to the Castellan MLflow server over HTTP.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_TRACKING_URI = "http://127.0.0.1:5001"
DEFAULT_MODEL_NAME = "castellan"
MODEL_TYPE = "castellan-code-version"
# Historical runs behind the registered versions, pinned to the SHA-256 of their stored
# artifacts (read from the Castellan MLflow artifact store, read-only, on 2027-01-01).
HISTORICAL_EVIDENCE_RUNS: dict[str, dict[str, str]] = {
    "f6481fb8d833464fa21901ea7d0a891b": {  # champion, accepted MVP paired full 9a29df58
        "full.json": "1a813a57416a78f8d4b746bdf71c3b801956520ddac2f10100c4db2b8b7b3159",
        "per_question_rows.json": "6cb5e25bb9a89a8242d6968cf17192fd6736fea5d75688d40187fb7e11e7272c",
    },
    "d0725e84755c4963b10d9a746cf558d4": {  # v1.8.0 baseline
        "proto_bench_v180_full_2411685_20261221_235034Z.json":
            "df17219eef808bf9e54a87a5aeb63b41ede194d936bb2e4fb33e484f9314f055",
    },
}
EVIDENCE_KEY_ENV = "CASTELLAN_EVIDENCE_KEY_FILE"
DEFAULT_EVIDENCE_KEY = Path.home() / "castellan-mlflow" / "evidence.key"
SIGNATURE_TAG = "evidence_hmac_sha256"
LINEAGE_KEYS = ("git_commit", "dataset_sha256", "results_sha256", "results_run_id", "version_label",
                "role", "evidence")


class RegistryError(RuntimeError):
    pass


class Client:
    def __init__(self, base_uri: str):
        self.base_uri = base_uri.rstrip("/")
        if urllib.parse.urlparse(self.base_uri).port == 5000:
            raise RegistryError("refusing to use port 5000 (Tokyo Eye MLflow)")

    def call(self, method: str, path: str, data: dict | None = None, ok404: bool = False) -> dict | None:
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(self.base_uri + path, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            raise RegistryError(f"{method} {path}: HTTP {e.code} {e.read()[:300].decode(errors='replace')}") from e

    def get(self, endpoint: str, ok404: bool = False, **params: Any) -> dict | None:
        return self.call("GET", f"/api/2.0/mlflow/{endpoint}?{urllib.parse.urlencode(params)}", ok404=ok404)

    def post(self, endpoint: str, data: dict, ok404: bool = False) -> dict | None:
        return self.call("POST", f"/api/2.0/mlflow/{endpoint}", data, ok404=ok404)

    def download(self, run_id: str, path: str) -> bytes:
        q = urllib.parse.urlencode({"path": path, "run_uuid": run_id})
        req = urllib.request.Request(self.base_uri + "/get-artifact?" + q, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            raise RegistryError(f"GET artifact {path}: HTTP {e.code}") from e
        except (urllib.error.URLError, OSError) as e:
            raise RegistryError(f"GET artifact {path}: {e}") from e


def _kv(items: list[dict] | None) -> dict[str, str]:
    return {i["key"]: i["value"] for i in items or []}


def get_run(c: Client, run_id: str) -> dict:
    res = c.get("runs/get", run_id=run_id)
    assert res is not None
    return res["run"]


def ensure_registered_model(c: Client, name: str) -> None:
    if c.get("registered-models/get", ok404=True, name=name) is None:
        c.post("registered-models/create", {
            "name": name,
            "description": ("Castellan code versions with benchmark lineage. Not servable models. "
                            "Aliases champion/challenger move only by Ray's explicit decision."),
        })


def find_version_by_label(c: Client, name: str, label: str) -> dict | None:
    res = c.get("model-versions/search", filter=f"name='{name}'", max_results=1000, ok404=True)
    for mv in (res or {}).get("model_versions", []):
        if _kv(mv.get("tags")).get("version_label") == label:
            return mv
    return None


def evidence_problem(run: dict) -> str | None:
    """Why a run cannot back a registered version, challenger or champion; None if it can.

    Historical runs are eligible only if they are one of the two runs already behind the
    registered versions (f6481fb8, champion 9a29df58; d0725e84, v1.8.0 baseline). Any other
    run must be a completed benchmark attempt with release_evidence=true; require_evidence_run
    then also checks the stored results file itself.
    """
    info = run.get("info", {})
    tags = _kv(run.get("data", {}).get("tags"))
    status = info.get("status")
    if tags.get("historical") == "true" and info.get("run_id") not in HISTORICAL_EVIDENCE_RUNS:
        return "historical run is not one of the runs behind the registered versions"
    if status != "FINISHED":
        return f"run status is {status}, not FINISHED (failed or unfinished attempt)"
    attempt = tags.get("attempt_status")
    if attempt is not None and attempt != "completed":
        return f"attempt_status is {attempt}, not completed"
    if tags.get("release_evidence") == "false":
        return "run is marked release_evidence=false"
    if tags.get("benchmark_ok") == "false":
        return "benchmark did not pass (benchmark_ok=false)"
    if tags.get("replay") == "true":
        return "run is a replay or standalone re-log of a saved results file"
    if tags.get("logged_by") == "standalone_logger":
        return "run was logged by the standalone logger, not by a benchmark attempt"
    if tags.get("release_result") == "false":
        return "run is marked release_result=false"
    if tags.get("pipeline_check"):
        return "run is a pipeline check, not a release result"
    if tags.get("benchmark_kind") == "proto" and tags.get("historical") != "true":
        return "proto_bench runs the legacy v1.8.0 engine and judges by projection, not release evidence"
    mode = tags.get("mode")
    if mode is not None and mode != "full":
        return f"run mode is {mode!r}, not 'full' (a canary or subset cannot stand in for the full 500-question benchmark)"
    run_flavor = tags.get("run_flavor")
    if run_flavor is not None and run_flavor != "full":
        return f"run_flavor is {run_flavor!r}, not 'full'"
    verdict = tags.get("verdict")
    if verdict is not None and verdict != "PARITY (PASS)":
        return f"benchmark verdict is {verdict!r}, not PARITY (PASS)"
    if tags.get("historical") != "true":
        if attempt is None:
            return "run is not a recorded benchmark attempt"
        if tags.get("benchmark_kind") != "paired":
            return "run is not a paired benchmark"
        if tags.get("release_evidence") != "true":
            return "run is not marked release_evidence=true"
        if tags.get("evidence_content_check") != "passed":
            return "results content check did not pass"
    return None


def paired_content_problem(doc: dict, attempt_commit: str | None) -> str | None:
    """Same content rule as scripts/castellan_mlflow_log.py, applied to the stored results file."""
    meta = doc.get("meta") or {}
    if meta.get("mode") != "full":
        return f"results mode is {meta.get('mode')!r}, not 'full'"
    records = doc.get("results")
    if not isinstance(records, list) or len(records) != 500:
        n = len(records) if isinstance(records, list) else 0
        return f"results hold {n} records, not 500"
    ids = [x.get("question_id") for x in records if isinstance(x, dict)]
    if len(ids) != 500 or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != 500:
        return "results do not hold 500 distinct questions"
    good = sum(1 for x in records if x.get("valid") is True and isinstance(x.get("match"), dict)
               and x["match"] and all(v is True for v in x["match"].values()))
    if good != 500:
        return f"only {good} of 500 questions are valid and matching"
    candidate = meta.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        return "results carry no full candidate commit"
    if not isinstance(attempt_commit, str) or candidate != attempt_commit:
        return "results candidate commit does not match the attempt commit"
    return None


def _logger():
    spec = importlib.util.spec_from_file_location(
        "castellan_mlflow_log_for_registry", Path(__file__).resolve().with_name("castellan_mlflow_log.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_key() -> bytes:
    path = Path(os.environ[EVIDENCE_KEY_ENV]).expanduser() if os.environ.get(EVIDENCE_KEY_ENV) else DEFAULT_EVIDENCE_KEY
    try:
        st = path.stat()
    except OSError:
        raise RegistryError(f"evidence key not found at {path}; cannot verify release evidence. "
                            "See docs/evals/castellan-benchmarks/README.md for how to create it") from None
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077:
        raise RegistryError(f"evidence key {path} must be a regular file readable only by its owner (chmod 600)")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise RegistryError(f"evidence key {path} is not owned by the current user")
    key = path.read_bytes()
    if len(key) < 32:
        raise RegistryError(f"evidence key {path} is shorter than 32 bytes")
    return key


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-12 * max(1.0, abs(b))


def verify_logged_contents(c: Client, run: dict, raw: bytes, doc: dict) -> str | None:
    """Recompute what the logger writes from the stored results and compare every metric,
    param, derived tag and table artifact. Returns a problem or None."""
    log = _logger()
    tags = _kv(run.get("data", {}).get("tags"))
    payload = log.build_payload(doc, raw, dataset_sha256=None,
                                git_commit=tags.get("attempt_git_commit") or None)
    got_metrics = {m["key"]: m["value"] for m in run["data"].get("metrics", [])}
    for k, v in payload["metrics"].items():
        if k not in got_metrics or not _close(float(got_metrics[k]), float(v)):
            return f"metric {k} does not match the stored results"
    extra = sorted(set(got_metrics) - set(payload["metrics"]))
    if extra:
        return f"metric {extra[0]} is not produced by the stored results"
    got_params = {p["key"]: p["value"] for p in run["data"].get("params", [])}
    for k, v in payload["params"].items():
        if got_params.get(k) != str(v):
            return f"param {k} does not match the stored results"
    for k, v in payload["tags"].items():
        if k in ("latency_note",):
            continue
        if tags.get(k) != str(v):
            return f"tag {k} does not match the stored results"
    run_id = run["info"]["run_id"]
    for art, data in payload["artifacts"].items():
        if art == "results.json":
            continue
        try:
            stored = c.download(run_id, art)
        except RegistryError as e:
            return f"artifact {art} unreadable ({e})"
        if stored != data:
            return f"artifact {art} does not match the stored results"
    return None


def require_evidence_run(c: Client, run_id: str, what: str) -> dict:
    run = get_run(c, run_id)
    problem = evidence_problem(run)
    if problem:
        raise RegistryError(f"refusing to {what}: run {run_id}: {problem}")
    tags = _kv(run.get("data", {}).get("tags"))
    if run_id in HISTORICAL_EVIDENCE_RUNS and tags.get("historical") == "true":
        for art, expected in HISTORICAL_EVIDENCE_RUNS[run_id].items():
            try:
                data = c.download(run_id, art)
            except RegistryError as e:
                raise RegistryError(f"refusing to {what}: run {run_id}: historical artifact {art} "
                                    f"unreadable ({e})") from e
            if hashlib.sha256(data).hexdigest() != expected:
                raise RegistryError(f"refusing to {what}: run {run_id}: historical artifact {art} "
                                    "does not match its pinned SHA-256")
        return run
    if tags.get("historical") == "true":
        raise RegistryError(f"refusing to {what}: run {run_id}: historical run is not pinned")
    try:
        raw = c.download(run_id, "results.json")
        doc = json.loads(raw)
    except (RegistryError, ValueError) as e:
        raise RegistryError(f"refusing to {what}: run {run_id}: stored results unreadable ({e})") from e
    results_sha = hashlib.sha256(raw).hexdigest()
    if tags.get("results_sha256") != results_sha:
        raise RegistryError(f"refusing to {what}: run {run_id}: stored results do not match results_sha256")
    problem = paired_content_problem(doc, tags.get("attempt_git_commit"))
    if problem:
        raise RegistryError(f"refusing to {what}: run {run_id}: {problem}")
    try:
        problem = verify_logged_contents(c, run, raw, doc)
    except Exception as e:  # results that cannot be recomputed are not evidence
        problem = f"stored results could not be recomputed ({type(e).__name__})"
    if problem:
        raise RegistryError(f"refusing to {what}: run {run_id}: {problem}")
    key = _load_key()
    candidate = str((doc.get("meta") or {}).get("candidate_sha") or "")
    msg = "\n".join(["castellan-evidence-v1", run_id, results_sha,
                     str(tags.get("attempt_git_commit") or ""), candidate]).encode()
    expected = hmac.new(key, msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(tags.get(SIGNATURE_TAG) or ""), expected):
        raise RegistryError(f"refusing to {what}: run {run_id}: evidence signature missing or invalid")
    return run


def register_version(c: Client, name: str, run_id: str, label: str, git_commit: str,
                     role: str, evidence: str = "", extra_tags: dict[str, str] | None = None) -> dict:
    existing = find_version_by_label(c, name, label)
    if existing is not None:
        print(f"skip {label}: already registered as version {existing['version']}")
        return existing
    run = require_evidence_run(c, run_id, "register a version")
    run_params = _kv(run["data"].get("params"))
    run_tags = _kv(run["data"].get("tags"))
    dataset = run_params.get("dataset_sha256", "")
    results_sha = run_params.get("results_sha256") or run_tags.get("results_sha256", "")
    experiment_id = run["info"]["experiment_id"]
    lineage = {
        "git_commit": git_commit,
        "dataset_sha256": dataset,
        "results_sha256": results_sha,
        "results_run_id": run_id,
        "version_label": label,
        "role": role,
        "evidence": evidence,
    }
    lineage.update(extra_tags or {})
    lm = c.post("logged-models", {
        "experiment_id": experiment_id,
        "name": re.sub(r"[^A-Za-z0-9_-]", "-", f"{name}-{label}"),
        "source_run_id": run_id,
        "model_type": MODEL_TYPE,
        "tags": [{"key": f"castellan.{k}", "value": str(v)} for k, v in lineage.items() if v != ""],
        "params": [{"key": k, "value": str(v)} for k, v in
                   (("git_commit", git_commit), ("dataset_sha256", dataset)) if v],
    })
    assert lm is not None
    model_id = lm["model"]["info"]["model_id"]
    c.call("PATCH", f"/api/2.0/mlflow/logged-models/{model_id}", {"model_id": model_id, "status": "LOGGED_MODEL_READY"})
    ensure_registered_model(c, name)
    source = lm["model"]["info"]["artifact_uri"]
    mv = c.post("model-versions/create", {
        "name": name,
        "source": source,
        "run_id": run_id,
        "model_id": model_id,
        "description": (f"Castellan {label} ({role}). Code version registered for lineage only; "
                        f"not a servable model. Evidence: {evidence}" if evidence else
                        f"Castellan {label} ({role}). Code version registered for lineage only; not a servable model."),
        "tags": [{"key": k, "value": str(v)} for k, v in lineage.items() if v != ""]
                + [{"key": "logged_model_id", "value": model_id},
                   {"key": "servable", "value": "false"}],
    })
    assert mv is not None
    version = mv["model_version"]
    print(f"registered {label} as {name} version {version['version']} (run {run_id}, logged model {model_id})")
    return version


def get_alias(c: Client, name: str, alias: str) -> dict | None:
    res = c.get("registered-models/alias", ok404=True, name=name, alias=alias)
    return res["model_version"] if res else None


def set_alias(c: Client, name: str, alias: str, version: str) -> None:
    c.post("registered-models/alias", {"name": name, "alias": alias, "version": str(version)})


def delete_alias(c: Client, name: str, alias: str) -> None:
    c.call("DELETE", "/api/2.0/mlflow/registered-models/alias", {"name": name, "alias": alias})


def summary_for_run(c: Client, run_id: str) -> dict[str, Any]:
    run = get_run(c, run_id)
    return {
        "metrics": {m["key"]: m["value"] for m in run["data"].get("metrics", [])},
        "params": _kv(run["data"].get("params")),
        "tags": _kv(run["data"].get("tags")),
    }


def compare(c: Client, name: str, challenger_version: str) -> str:
    chal = c.get("model-versions/get", name=name, version=str(challenger_version))
    assert chal is not None
    chal_mv = chal["model_version"]
    champ_mv = get_alias(c, name, "champion")
    lines = [f"Registered model: {name}", ""]
    cols = []
    for title, mv in (("champion", champ_mv), ("challenger", chal_mv)):
        if mv is None:
            cols.append((title, None, None))
            continue
        tags = _kv(mv.get("tags"))
        run_id = tags.get("results_run_id") or mv.get("run_id")
        cols.append((title, mv, summary_for_run(c, run_id) if run_id else None))
    for title, mv, summ in cols:
        if mv is None:
            lines.append(f"{title}: (none)")
            continue
        tags = _kv(mv.get("tags"))
        lines.append(f"{title}: version {mv['version']} label={tags.get('version_label')} "
                     f"commit={tags.get('git_commit')} dataset={tags.get('dataset_sha256', '')[:16]} "
                     f"run={tags.get('results_run_id')}")
        if summ:
            keys = sorted(k for k in summ["metrics"] if not k.startswith("projection_not_measured_"))
            for k in keys:
                lines.append(f"    {k} = {summ['metrics'][k]}")
            for k in ("paired_verdict", "historical", "replay"):
                if k in summ["tags"]:
                    lines.append(f"    tag {k} = {summ['tags'][k]}")
    champ_ds = _kv(champ_mv.get("tags")).get("dataset_sha256") if champ_mv else None
    chal_ds = _kv(chal_mv.get("tags")).get("dataset_sha256")
    if champ_ds and chal_ds and champ_ds != chal_ds:
        lines.append("WARNING: champion and challenger used different dataset SHA-256 values; not comparable.")
    lines.append("")
    lines.append("Recall@8/nDCG are retrieval scores on the measurable questions (479 of 500 in the full run), "
                 "not answer accuracy. Latency is warm prefetch only.")
    return "\n".join(lines)


def promote(c: Client, name: str, challenger_version: str, confirm: str | None) -> int:
    print(compare(c, name, challenger_version))
    if confirm != name:
        print(f"No alias moved. Promotion needs Ray's explicit yes, passed as --confirm {name!r}.")
        return 2
    target = c.get("model-versions/get", name=name, version=str(challenger_version))
    assert target is not None
    target_tags = _kv(target["model_version"].get("tags"))
    target_run = target_tags.get("results_run_id") or target["model_version"].get("run_id")
    if not target_run:
        raise RegistryError(f"refusing to promote version {challenger_version}: no linked results run")
    require_evidence_run(c, target_run, f"promote version {challenger_version}")
    previous = get_alias(c, name, "champion")
    set_alias(c, name, "champion", challenger_version)
    current = get_alias(c, name, "challenger")
    if current is not None and str(current["version"]) == str(challenger_version):
        delete_alias(c, name, "challenger")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    c.post("model-versions/set-tag", {"name": name, "version": str(challenger_version),
                                      "key": "promoted_to_champion_at", "value": stamp})
    if previous is not None:
        c.post("model-versions/set-tag", {"name": name, "version": str(challenger_version),
                                          "key": "previous_champion_version", "value": str(previous["version"])})
    print(f"champion is now version {challenger_version} (previous: "
          f"{previous['version'] if previous else 'none'})")
    return 0


def show(c: Client, name: str) -> None:
    res = c.get("registered-models/get", ok404=True, name=name)
    if res is None:
        print(f"registered model {name} does not exist")
        return
    rm = res["registered_model"]
    aliases = {a["alias"]: a["version"] for a in rm.get("aliases", [])}
    print(f"{name}: aliases {json.dumps(aliases, sort_keys=True)}")
    versions = c.get("model-versions/search", filter=f"name='{name}'", max_results=1000) or {}
    for mv in sorted(versions.get("model_versions", []), key=lambda m: int(m["version"])):
        tags = _kv(mv.get("tags"))
        held = [a for a, v in aliases.items() if str(v) == str(mv["version"])]
        print(f"  v{mv['version']} {tags.get('version_label')} role={tags.get('role')} "
              f"commit={tags.get('git_commit')} run={tags.get('results_run_id')} "
              f"logged_model={tags.get('logged_model_id')} aliases={held}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tracking-uri", default=DEFAULT_TRACKING_URI)
    parser.add_argument("--name", default=DEFAULT_MODEL_NAME)
    sub = parser.add_subparsers(dest="cmd", required=True)
    rv = sub.add_parser("register-version", help="register a version with lineage to a benchmark run")
    rv.add_argument("--run-id", required=True)
    rv.add_argument("--label", required=True)
    rv.add_argument("--git-commit", required=True)
    rv.add_argument("--role", default="version")
    rv.add_argument("--evidence", default="")
    rc = sub.add_parser("register-challenger", help="register a candidate run as a version and mark it challenger")
    rc.add_argument("--run-id", required=True)
    rc.add_argument("--label", required=True)
    rc.add_argument("--git-commit", required=True)
    rc.add_argument("--evidence", default="")
    pr = sub.add_parser("promote", help="show champion vs challenger; move aliases only with --confirm NAME")
    pr.add_argument("--version", required=True)
    pr.add_argument("--confirm", default=None)
    sub.add_parser("show", help="list versions and aliases")
    cp = sub.add_parser("compare", help="print champion vs a version")
    cp.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    c = Client(args.tracking_uri)
    try:
        if args.cmd == "register-version":
            register_version(c, args.name, args.run_id, args.label, args.git_commit, args.role, args.evidence)
        elif args.cmd == "register-challenger":
            mv = register_version(c, args.name, args.run_id, args.label, args.git_commit, "challenger",
                                  args.evidence)
            set_alias(c, args.name, "challenger", mv["version"])
            print(f"challenger -> version {mv['version']} (champion unchanged)")
        elif args.cmd == "promote":
            return promote(c, args.name, args.version, args.confirm)
        elif args.cmd == "compare":
            print(compare(c, args.name, args.version))
        elif args.cmd == "show":
            show(c, args.name)
    except RegistryError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
