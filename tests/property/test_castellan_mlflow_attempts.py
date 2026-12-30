"""Attempt recording and fail-stop logging (synthetic data and the saved live canary results)."""

from __future__ import annotations

import importlib.util
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "property"))
from test_castellan_mlflow_log import FakeMLflow, _paired_doc, _write  # noqa: E402

SAVED_LIVE = Path.home() / "Documents/castellan-mlflow-live-canary-20261223/canary-live.json"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def log():
    return _load("castellan_mlflow_log")


@pytest.fixture(scope="module")
def reg():
    return _load("castellan_mlflow_registry")


def _tags(run):
    return {t["key"]: t["value"] for t in run["data"].get("tags", [])}


def _saved_or_synthetic(tmp_path):
    if SAVED_LIVE.exists():
        p = tmp_path / "results.json"
        p.write_bytes(SAVED_LIVE.read_bytes())
        return p
    return _write(tmp_path, _paired_doc())


# --- Gap 1: fail-stop by default -------------------------------------------------------

def test_standalone_logger_fails_by_default_when_unreachable(tmp_path):
    path = _saved_or_synthetic(tmp_path)
    for extra in ([], ["--qualification"]):
        r = subprocess.run([sys.executable, str(ROOT / "scripts/castellan_mlflow_log.py"), str(path),
                            "--tracking-uri", "http://127.0.0.1:9", *extra],
                           capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 3, r.stderr


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(step=st.sampled_from(["runs/create", "runs/log-batch", "upload", "runs/update", "readback"]),
       qualification=st.booleans())
def test_any_failing_write_step_raises(log, tmp_path_factory, step, qualification):
    tmp_path = tmp_path_factory.mktemp("fail")
    path = _saved_or_synthetic(tmp_path)
    fake = FakeMLflow(corrupt_readback=(step == "readback"))
    fake.fail_step = None if step == "readback" else step
    with fake:
        with pytest.raises(log.MLflowLogError):
            log.log_results_file(path, tracking_uri=fake.uri, qualification=qualification)


# --- Gap 2: every attempt recorded -----------------------------------------------------

def test_attempt_started_before_work_and_completed_in_same_run(log, tmp_path):
    path = _saved_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri=fake.uri,
                                  git_commit="a" * 40) as attempt:
            assert len(fake.runs) == 1
            run = fake.runs[attempt.run_id]
            assert run["info"]["status"] == "RUNNING"
            assert _tags(run)["attempt_status"] == "started"
            info = attempt.complete(path)
        assert len(fake.runs) == 1
        run = fake.runs[info["run_id"]]
        assert run["info"]["status"] == "FINISHED"
        assert _tags(run)["attempt_status"] == "completed"
        assert _tags(run)["release_evidence"] == "true"


STAGES = ["benchmark", "logging"]
EXCS = [RuntimeError, ValueError, KeyError, AssertionError, KeyboardInterrupt]


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(stage=st.sampled_from(STAGES), exc=st.sampled_from(EXCS),
       message=st.text(max_size=40))
def test_any_exception_at_any_stage_leaves_exactly_one_failed_attempt(log, tmp_path_factory, stage, exc, message):
    tmp_path = tmp_path_factory.mktemp("crash")
    path = _saved_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        expected = log.MLflowLogError if stage == "logging" else exc
        with pytest.raises(expected):
            with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri=fake.uri) as attempt:
                attempt.stage = stage
                if stage == "logging":
                    fake.fail_writes = True
                    attempt.complete(path)
                raise exc(message)
        assert len(fake.runs) == 1
        run = next(iter(fake.runs.values()))
        tags = _tags(run)
        if stage == "logging":
            # MLflow itself is refusing writes: the attempt cannot be marked, so it stays
            # visibly unfinished and can never count as evidence.
            assert run["info"]["status"] == "RUNNING"
            assert tags["attempt_status"] == "started"
        else:
            assert run["info"]["status"] == "FAILED"
            assert tags["attempt_status"] == "failed"
            assert tags["failure_stage"] == stage
            assert len(tags["failure_traceback_sha256"]) == 64
        assert tags["release_evidence"] == "false"
        if message.strip() and len(message.strip()) > 6:
            blob = json.dumps(run)
            assert message not in blob


def test_failure_record_never_stores_exception_text(log, tmp_path):
    secret = "postgresql://user:hunter2secret@127.0.0.1/db"
    with FakeMLflow() as fake:
        with pytest.raises(RuntimeError):
            with log.recorded_attempt(benchmark="proto", mode="canary", tracking_uri=fake.uri):
                raise RuntimeError(secret)
        assert "hunter2secret" not in json.dumps(fake.runs)


def test_start_failure_raises_and_runs_no_work(log):
    ran = []
    with pytest.raises(log.MLflowLogError):
        with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri="http://127.0.0.1:9"):
            ran.append(1)
    assert ran == []


def test_start_refuses_tokyo_eye_port(log):
    with pytest.raises(log.MLflowLogError):
        with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri="http://127.0.0.1:5000"):
            pass


def test_sigterm_marks_attempt_failed(log, tmp_path):
    script = tmp_path / "child.py"
    script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from scripts.castellan_mlflow_log import recorded_attempt\n"
        "with recorded_attempt(benchmark='paired', mode='canary', tracking_uri=sys.argv[1]):\n"
        "    print('ready', flush=True)\n"
        "    time.sleep(30)\n")
    with FakeMLflow() as fake:
        proc = subprocess.Popen([sys.executable, str(script), fake.uri], stdout=subprocess.PIPE, text=True,
                                cwd=ROOT)
        assert proc.stdout.readline().startswith("MLflow attempt recorded")
        assert proc.stdout.readline().strip() == "ready"
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
        assert proc.returncode != 0
        assert len(fake.runs) == 1
        run = next(iter(fake.runs.values()))
        assert run["info"]["status"] == "FAILED"
        assert _tags(run)["failure_class"] == "signal:SIGTERM"


def test_sigkill_leaves_visible_unfinished_attempt(log, tmp_path):
    script = tmp_path / "child.py"
    script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from scripts.castellan_mlflow_log import recorded_attempt\n"
        "with recorded_attempt(benchmark='paired', mode='canary', tracking_uri=sys.argv[1]):\n"
        "    print('ready', flush=True)\n"
        "    time.sleep(30)\n")
    with FakeMLflow() as fake:
        proc = subprocess.Popen([sys.executable, str(script), fake.uri], stdout=subprocess.PIPE, text=True,
                                cwd=ROOT)
        assert proc.stdout.readline().startswith("MLflow attempt recorded")
        assert proc.stdout.readline().strip() == "ready"
        proc.kill()
        proc.wait(timeout=10)
        assert len(fake.runs) == 1
        run = next(iter(fake.runs.values()))
        assert run["info"]["status"] == "RUNNING"
        assert _tags(run)["attempt_status"] == "started"


def test_no_mlflow_sidecar_marks_not_release_evidence(log, tmp_path):
    path = _write(tmp_path, _paired_doc())
    side = log.mark_not_release_evidence(path)
    assert side.exists() and "not release evidence" in side.read_text()


def test_failed_benchmark_verdict_is_not_release_evidence(log, tmp_path):
    path = _saved_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri=fake.uri) as attempt:
            info = attempt.complete(path, benchmark_ok=False)
        tags = _tags(fake.runs[info["run_id"]])
        assert tags["release_evidence"] == "false" and tags["benchmark_ok"] == "false"


# --- Registry refuses failed or unfinished attempts ------------------------------------

def _run(status, **tags):
    return {"info": {"status": status}, "data": {"tags": [{"key": k, "value": v} for k, v in tags.items()]}}


@given(status=st.sampled_from(["RUNNING", "FAILED", "KILLED", "SCHEDULED"]))
def test_unfinished_or_failed_status_is_never_evidence(reg, status):
    assert reg.evidence_problem(_run(status)) is not None


def test_registry_evidence_rules(reg):
    assert reg.evidence_problem(_run("FINISHED")) is None  # legacy run without attempt tags
    assert reg.evidence_problem(_run("FINISHED", attempt_status="completed", release_evidence="true")) is None
    assert reg.evidence_problem(_run("FINISHED", attempt_status="failed")) is not None
    assert reg.evidence_problem(_run("FINISHED", attempt_status="started")) is not None
    assert reg.evidence_problem(_run("FINISHED", release_evidence="false")) is not None
    assert reg.evidence_problem(_run("FINISHED", benchmark_ok="false")) is not None


def test_dead_port_5000_logger_removed():
    src = (ROOT / "scripts/proto_bench.py").read_text()
    assert "MLflowLogger" not in src and "127.0.0.1:5000" not in src


# --- Steering checks: verdicts and laundering ------------------------------------------

def test_proto_bench_passes_real_verdict_not_constant_true():
    src = (ROOT / "scripts/proto_bench.py").read_text()
    assert "benchmark_ok=True" not in src
    assert 'benchmark_ok=verdict == "PARITY (PASS)"' in src


def test_proto_regression_attempt_is_not_release_evidence(log, tmp_path):
    doc = {"git_commit": "b" * 40, "git_branch": "x", "engine": "v1.8.0-legacy", "run_flavor": "canary",
           "questions_count": 1, "summary": {"mean_recall_at_8": 0.5, "verdict": "REGRESSION (FAIL)"},
           "results": [{"question_id": "q1", "question_type": "multi-session", "latency_ms": 5.0,
                        "turn_ids_retrieved": [1], "recall_at_k": 0.5, "ndcg_at_k": 0.5, "mrr": 0.5,
                        "window_hit": False}]}
    path = _write(tmp_path, doc)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="proto", mode="canary", tracking_uri=fake.uri) as attempt:
            info = attempt.complete(path, benchmark_ok=("REGRESSION (FAIL)" == "PARITY (PASS)"))
        tags = _tags(fake.runs[info["run_id"]])
        assert tags["release_evidence"] == "false" and tags["benchmark_ok"] == "false"


def test_standalone_logger_output_is_never_release_evidence(log, reg, tmp_path):
    path = _saved_or_synthetic(tmp_path)
    for replay_of in (None, "saved file"):
        with FakeMLflow() as fake:
            info = log.log_results_file(path, tracking_uri=fake.uri, replay_of=replay_of)
            run = fake.runs[info["run_id"]]
            tags = _tags(run)
            assert tags["release_evidence"] == "false"
            assert tags["replay"] == "true"
            assert reg.evidence_problem(run) is not None


def test_registry_blocks_replays_pipeline_checks_but_keeps_history(reg):
    # existing historical runs and the champion lineage: FINISHED, historical=true, no attempt tags
    assert reg.evidence_problem(_run("FINISHED", historical="true",
                                     import_kind="accepted_mvp_paired")) is None
    assert reg.evidence_problem(_run("FINISHED", historical="true",
                                     import_kind="copied_from_tokyo_eye_mlflow")) is None
    # the Dec 23 live pipeline check
    assert reg.evidence_problem(_run("FINISHED", pipeline_check="live", release_result="false")) is not None
    # replays logged before this change
    assert reg.evidence_problem(_run("FINISHED", replay="true")) is not None
    # completed live attempt
    assert reg.evidence_problem(_run("FINISHED", attempt_status="completed", release_evidence="true")) is None
