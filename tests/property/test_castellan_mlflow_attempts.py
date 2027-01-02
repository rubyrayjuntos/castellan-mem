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

def _full_500_doc(candidate="a" * 40):
    doc = _paired_doc(500)
    doc["meta"]["mode"] = "full"
    doc["meta"]["candidate_sha"] = candidate
    return doc


SAVED_FULL = Path.home() / "Documents/castellan-mvp-eval-results-9a29df58/full.json"
CHAMPION_RUN = "f6481fb8d833464fa21901ea7d0a891b"
BASELINE_RUN = "d0725e84755c4963b10d9a746cf558d4"


def _saved_full_or_synthetic(tmp_path):
    if SAVED_FULL.exists():
        p = tmp_path / "full.json"
        p.write_bytes(SAVED_FULL.read_bytes())
        return p, json.loads(SAVED_FULL.read_text())["meta"]["candidate_sha"]
    return _write(tmp_path, _full_500_doc()), "a" * 40


def test_attempt_started_before_work_and_completed_in_same_run(log, tmp_path):
    path, commit = _saved_full_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit=commit) as attempt:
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
    assert reg.evidence_problem(_run("FINISHED")) is not None  # untracked run is not an attempt
    assert reg.evidence_problem(_eligible()) is None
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
    # only the historical runs behind registered versions stay eligible
    assert reg.evidence_problem(_run_id(CHAMPION_RUN, "FINISHED", historical="true", mode="full",
                                        import_kind="accepted_mvp_paired")) is None
    assert reg.evidence_problem(_run_id(BASELINE_RUN, "FINISHED", historical="true",
                                        import_kind="copied_from_tokyo_eye_mlflow")) is None
    # a stray historical canary cannot be registered
    assert reg.evidence_problem(_run_id("7bb53d89" + "0" * 24, "FINISHED", historical="true",
                                        import_kind="copied_from_tokyo_eye_mlflow")) is not None
    # the Dec 23 live pipeline check
    assert reg.evidence_problem(_run("FINISHED", pipeline_check="live", release_result="false")) is not None
    # replays logged before this change
    assert reg.evidence_problem(_run("FINISHED", replay="true")) is not None
    # completed live attempt
    assert reg.evidence_problem(_eligible()) is None


# --- Hole 1: verify contents before FINISHED / release_evidence=true, read back all tags ---

def _proto_doc(mode="full", verdict="PARITY (PASS)"):
    return {
        "git_commit": "b" * 40, "git_branch": "x", "engine": "v1.8.0-legacy", "run_flavor": mode,
        "questions_count": 1, "summary": {"mean_recall_at_8": 0.5, "verdict": verdict},
        "results": [{"question_id": "q1", "question_type": "multi-session", "latency_ms": 5.0,
                     "turn_ids_retrieved": [1], "recall_at_k": 0.5, "ndcg_at_k": 0.5, "mrr": 0.5,
                     "window_hit": False}],
    }


def _paired_full_doc():
    doc = _paired_doc()
    doc["meta"]["mode"] = "full"
    return doc


def test_failed_metric_readback_with_unreachable_fail_never_leaves_acceptable_run(log, reg, tmp_path):
    path = _write(tmp_path, _paired_full_doc())
    with FakeMLflow(corrupt_readback=True) as fake:
        fake.fail_writes_after_corrupt_readback = True
        with pytest.raises(log.MLflowLogError):
            with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri) as attempt:
                attempt.complete(path)
        run = next(iter(fake.runs.values()))
        tags = _tags(run)
        assert run["info"]["status"] == "RUNNING"
        assert tags["release_evidence"] == "false"
        assert tags["attempt_status"] != "completed"
        assert reg.evidence_problem(run) is not None


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(bad_tag=st.sampled_from([
    "benchmark_kind", "results_sha256", "paired_verdict", "arms", "git_commit",
    "mode", "latency_note", "run_class", "attempt_id", "attempt_benchmark", "benchmark_ok",
]))
def test_corrupted_any_tag_fails_readback_and_never_leaves_acceptable_run(log, reg, tmp_path_factory, bad_tag):
    tmp_path = tmp_path_factory.mktemp("tag")
    path = _write(tmp_path, _paired_full_doc())
    with FakeMLflow() as fake:
        fake.corrupt_tag = bad_tag
        fake.fail_writes_after_corrupt_readback = True
        with pytest.raises(log.MLflowLogError):
            with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri) as attempt:
                attempt.complete(path)
        run = next(iter(fake.runs.values()))
        tags = _tags(run)
        assert run["info"]["status"] == "RUNNING"
        assert tags["release_evidence"] == "false"
        assert tags["attempt_status"] != "completed"
        assert reg.evidence_problem(run) is not None


def test_standalone_logger_reads_back_all_tags(log, tmp_path):
    path = _write(tmp_path, _paired_full_doc())
    with FakeMLflow() as fake:
        fake.corrupt_tag = "paired_verdict"
        with pytest.raises(log.MLflowLogError, match="tag"):
            log.log_results_file(path, tracking_uri=fake.uri)


# --- Hole 2: body returns normally or SystemExit(0) without completing -----------------

def test_normal_return_without_complete_marks_failed_and_raises(log, reg):
    with FakeMLflow() as fake:
        with pytest.raises(log.MLflowLogError):
            with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri):
                pass
        assert len(fake.runs) == 1
        run = next(iter(fake.runs.values()))
        assert run["info"]["status"] == "FAILED"
        assert _tags(run)["attempt_status"] == "failed"
        assert _tags(run)["release_evidence"] == "false"
        assert reg.evidence_problem(run) is not None


@settings(max_examples=10, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(code=st.sampled_from([0, None, 1, 2, "early-exit"]))
def test_system_exit_without_complete_always_marks_failed_and_fails_caller(log, reg, code):
    with FakeMLflow() as fake:
        expected = log.MLflowLogError if code in (0, None) else SystemExit
        with pytest.raises(expected):
            with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri):
                raise SystemExit(code)
        assert len(fake.runs) == 1
        run = next(iter(fake.runs.values()))
        assert run["info"]["status"] == "FAILED"
        assert _tags(run)["attempt_status"] == "failed"
        assert _tags(run)["release_evidence"] == "false"
        assert reg.evidence_problem(run) is not None


def test_system_exit_zero_after_complete_stays_completed(log, tmp_path):
    path = _write(tmp_path, _paired_full_doc())
    with FakeMLflow() as fake:
        with pytest.raises(SystemExit) as exc:
            with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri) as attempt:
                attempt.complete(path)
                raise SystemExit(0)
        assert exc.value.code == 0
        run = next(iter(fake.runs.values()))
        assert run["info"]["status"] == "FINISHED"
        assert _tags(run)["attempt_status"] == "completed"


# --- Hole 3: narrow release_evidence rule (paired + full + benchmark_ok only) ----------

@settings(max_examples=32, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    kind=st.sampled_from(["paired", "proto"]),
    mode=st.sampled_from(["full", "canary", "limit10"]),
    benchmark_ok=st.booleans(),
)
def test_only_passing_full_paired_is_release_evidence(log, reg, tmp_path_factory, kind, mode, benchmark_ok):
    tmp_path = tmp_path_factory.mktemp("ev")
    if kind == "paired":
        doc = _paired_doc()
        doc["meta"]["mode"] = mode
    else:
        verdict = "PARITY (PASS)" if benchmark_ok and mode in ("full", "canary") else (
            "REGRESSION (FAIL)" if mode in ("full", "canary") else "EXPLORATORY (NO VERDICT)"
        )
        doc = _proto_doc(mode=mode, verdict=verdict)
    path = _write(tmp_path, doc)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark=kind, mode=mode, tracking_uri=fake.uri) as attempt:
            info = attempt.complete(path, benchmark_ok=benchmark_ok)
        run = fake.runs[info["run_id"]]
        tags = _tags(run)
        should_be_evidence = False  # these documents never hold 500 distinct questions
        assert info["release_evidence"] is should_be_evidence
        assert tags["release_evidence"] == ("true" if should_be_evidence else "false")
        if should_be_evidence:
            assert reg.evidence_problem(run) is None
        else:
            assert reg.evidence_problem(run) is not None


def test_registry_refuses_canary_and_new_proto_even_without_release_evidence_tag(reg):
    # A 30-question canary alone must never be registered/promoted as full release evidence.
    assert reg.evidence_problem(_run("FINISHED", mode="canary", benchmark_kind="paired")) is not None
    assert reg.evidence_problem(_run("FINISHED", historical="true", mode="canary",
                                     import_kind="accepted_mvp_paired")) is not None
    assert reg.evidence_problem(_run("FINISHED", run_flavor="canary", verdict="REGRESSION (FAIL)",
                                     historical="true")) is not None
    # A new legacy-engine proto run (not historical) must never be registered/promoted.
    assert reg.evidence_problem(_run("FINISHED", benchmark_kind="proto", mode="full")) is not None
    # Historical full runs behind registered versions remain allowed, only by run id.
    assert reg.evidence_problem(_run_id(CHAMPION_RUN, "FINISHED", historical="true", mode="full",
                                        import_kind="accepted_mvp_paired")) is None
    assert reg.evidence_problem(_run_id(BASELINE_RUN, "FINISHED", historical="true", run_flavor="full",
                                        verdict="PARITY (PASS)",
                                        import_kind="copied_from_tokyo_eye_mlflow")) is None
    assert reg.evidence_problem(_run("FINISHED", historical="true", mode="full",
                                     import_kind="accepted_mvp_paired")) is not None


# --- Hole 4: proto_bench.py exits non-zero on REGRESSION (FAIL) ------------------------

def test_proto_bench_exits_nonzero_on_regression(monkeypatch):
    spec = importlib.util.spec_from_file_location("proto_bench_under_test", ROOT / "scripts/proto_bench.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    async def fake_run(**kwargs):
        return {"verdict": "REGRESSION (FAIL)"}

    monkeypatch.setattr(mod, "run_benchmark", fake_run)
    monkeypatch.setattr(sys, "argv", ["proto_bench.py", "--canary", "--no-mlflow"])
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code != 0


def test_proto_bench_exits_zero_on_parity_or_exploratory(monkeypatch):
    spec = importlib.util.spec_from_file_location("proto_bench_under_test2", ROOT / "scripts/proto_bench.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    for verdict in ("PARITY (PASS)", "EXPLORATORY (NO VERDICT)"):
        async def fake_run(**kwargs):
            return {"verdict": verdict}

        monkeypatch.setattr(mod, "run_benchmark", fake_run)
        monkeypatch.setattr(sys, "argv", ["proto_bench.py", "--canary", "--no-mlflow"])
        mod.main()  # should not raise SystemExit(non-zero)


def _run_id(run_id, status, **tags):
    run = _run(status, **tags)
    run["info"]["run_id"] = run_id
    return run


def _eligible():
    return _run("FINISHED", attempt_status="completed", release_evidence="true",
                benchmark_kind="paired", mode="full", evidence_content_check="passed")


# --- Content required for release evidence ---------------------------------------------

def test_saved_full_results_are_release_evidence(log, reg, tmp_path):
    path, commit = _saved_full_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit=commit) as attempt:
            info = attempt.complete(path)
        run = fake.runs[info["run_id"]]
        assert info["release_evidence"] is True
        assert _tags(run)["evidence_content_check"] == "passed"
        assert reg.evidence_problem(run) is None
        assert reg.paired_content_problem(json.loads(path.read_text()), commit) is None


def test_relabeled_canary_is_not_release_evidence(log, reg, tmp_path):
    src = SAVED_LIVE if SAVED_LIVE.exists() else None
    doc = json.loads(src.read_text()) if src else _paired_doc(30)
    doc["meta"]["mode"] = "full"
    path = _write(tmp_path, doc)
    commit = doc["meta"].get("candidate_sha") or "a" * 40
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit=commit) as attempt:
            info = attempt.complete(path)
        run = fake.runs[info["run_id"]]
        assert info["release_evidence"] is False
        assert _tags(run)["release_evidence"] == "false"
        assert run["info"]["status"] == "FINISHED"
        assert reg.evidence_problem(run) is not None


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(defect=st.sampled_from(["none", "drop", "duplicate", "invalid", "mismatch", "no_match",
                               "wrong_commit", "no_attempt_commit", "short_candidate"]),
       idx=st.integers(min_value=0, max_value=499))
def test_release_evidence_requires_500_distinct_valid_matching_and_same_commit(
        log, reg, tmp_path_factory, defect, idx):
    tmp_path = tmp_path_factory.mktemp("content")
    doc = _full_500_doc()
    commit = "a" * 40
    if defect == "drop":
        doc["results"].pop(idx)
    elif defect == "duplicate":
        doc["results"][idx]["question_id"] = doc["results"][(idx + 1) % 500]["question_id"]
    elif defect == "invalid":
        doc["results"][idx]["valid"] = False
    elif defect == "mismatch":
        doc["results"][idx]["match"]["sha256"] = False
    elif defect == "no_match":
        doc["results"][idx]["match"] = {}
    elif defect == "wrong_commit":
        commit = "b" * 40
    elif defect == "short_candidate":
        doc["meta"]["candidate_sha"] = "a" * 8
    attempt_commit = None if defect == "no_attempt_commit" else commit
    path = _write(tmp_path, doc)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit=attempt_commit) as attempt:
            info = attempt.complete(path)
        run = fake.runs[info["run_id"]]
        expected = defect == "none"
        assert info["release_evidence"] is expected
        assert (reg.evidence_problem(run) is None) is expected
        assert (log.paired_content_problem(doc, attempt_commit) is None) is expected
        assert (reg.paired_content_problem(doc, attempt_commit) is None) is expected


def test_registry_checks_stored_results_not_only_tags(log, reg, tmp_path):
    # A run whose tags claim release evidence but whose stored file is a relabeled canary is refused.
    doc = _paired_doc(30)
    doc["meta"]["mode"] = "full"
    path = _write(tmp_path, doc)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit="a" * 40) as attempt:
            info = attempt.complete(path)
        run = fake.runs[info["run_id"]]
        for t in run["data"]["tags"]:
            if t["key"] in ("release_evidence", "evidence_content_check"):
                t["value"] = "true" if t["key"] == "release_evidence" else "passed"
        assert reg.evidence_problem(run) is None  # tags alone look fine
        client = reg.Client(fake.uri)
        with pytest.raises(reg.RegistryError, match="500"):
            reg.require_evidence_run(client, info["run_id"], "register a version")

    path, commit = _saved_full_or_synthetic(tmp_path)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                                  git_commit=commit) as attempt:
            info = attempt.complete(path)
        reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


# --- Final gaps: registry re-verification, pinned historical hashes, signed evidence ------

import hashlib as _hashlib
import hmac as _hmac


@pytest.fixture(autouse=True)
def evidence_key(tmp_path_factory, monkeypatch):
    """Every test signs with a throwaway key, never the real ~/castellan-mlflow/evidence.key."""
    key_file = tmp_path_factory.mktemp("key") / "evidence.key"
    key_file.write_bytes(b"k" * 32)
    key_file.chmod(0o600)
    monkeypatch.setenv("CASTELLAN_EVIDENCE_KEY_FILE", str(key_file))
    return key_file


def _sign(key_file, run_id, raw, commit):
    msg = "\n".join(["castellan-evidence-v1", run_id, _hashlib.sha256(raw).hexdigest(), commit,
                       commit]).encode()
    return _hmac.new(key_file.read_bytes(), msg, _hashlib.sha256).hexdigest()


def _set(run, key, value):
    tags = run["data"]["tags"]
    tags[:] = [t for t in tags if t["key"] != key]
    tags.append({"key": key, "value": value})


def _logged_full(log, fake, tmp_path):
    path, commit = _saved_full_or_synthetic(tmp_path)
    with log.recorded_attempt(benchmark="paired", mode="full", tracking_uri=fake.uri,
                              git_commit=commit) as attempt:
        info = attempt.complete(path)
    return info, path, commit


def test_signed_full_run_is_accepted_by_registry(log, reg, tmp_path, evidence_key):
    with FakeMLflow() as fake:
        info, path, commit = _logged_full(log, fake, tmp_path)
        run = fake.runs[info["run_id"]]
        assert info["release_evidence"] is True
        assert _tags(run)["evidence_hmac_sha256"] == _sign(evidence_key, info["run_id"], path.read_bytes(), commit)
        reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


def test_missing_key_fails_closed_for_release_evidence(log, reg, tmp_path, monkeypatch, evidence_key):
    monkeypatch.setenv("CASTELLAN_EVIDENCE_KEY_FILE", str(tmp_path / "absent.key"))
    with FakeMLflow() as fake:
        with pytest.raises(log.MLflowLogError, match="evidence key"):
            _logged_full(log, fake, tmp_path)
        run = next(iter(fake.runs.values()))
        assert _tags(run).get("release_evidence") != "true"
    # a signed run cannot be verified without the key either
    monkeypatch.setenv("CASTELLAN_EVIDENCE_KEY_FILE", str(evidence_key))
    with FakeMLflow() as fake:
        info, _, _ = _logged_full(log, fake, tmp_path)
        monkeypatch.setenv("CASTELLAN_EVIDENCE_KEY_FILE", str(tmp_path / "absent.key"))
        with pytest.raises(reg.RegistryError, match="evidence key"):
            reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


def test_key_readable_by_others_is_refused(log, reg, tmp_path, evidence_key):
    evidence_key.chmod(0o644)
    with FakeMLflow() as fake:
        with pytest.raises(log.MLflowLogError, match="evidence key"):
            _logged_full(log, fake, tmp_path)


def test_canary_needs_no_key(log, tmp_path, monkeypatch):
    monkeypatch.setenv("CASTELLAN_EVIDENCE_KEY_FILE", str(tmp_path / "absent.key"))
    doc = _paired_doc(30)
    path = _write(tmp_path, doc)
    with FakeMLflow() as fake:
        with log.recorded_attempt(benchmark="paired", mode="canary", tracking_uri=fake.uri,
                                  git_commit="a" * 40) as attempt:
            info = attempt.complete(path)
        assert info["release_evidence"] is False


def test_forged_results_with_matching_hash_tag_is_refused(log, reg, tmp_path, evidence_key):
    # Attacker swaps results.json for another valid 500-question file and updates the hash tags,
    # but cannot produce the signature.
    with FakeMLflow() as fake:
        info, path, commit = _logged_full(log, fake, tmp_path)
        doc = json.loads(path.read_text())
        doc["meta"]["forged_note"] = "changed"
        forged = json.dumps(doc).encode()
        run = fake.runs[info["run_id"]]
        fake.artifacts[(info["run_id"], "results.json")] = forged
        new_sha = _hashlib.sha256(forged).hexdigest()
        _set(run, "results_sha256", new_sha)
        for prm in run["data"]["params"]:
            if prm["key"] == "results_sha256":
                prm["value"] = new_sha
        with pytest.raises(reg.RegistryError):
            reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(which=st.integers(min_value=0, max_value=3), bump=st.floats(min_value=0.01, max_value=5))
def test_tampered_metric_is_refused_even_when_signed(log, reg, tmp_path_factory, evidence_key, which, bump):
    tmp_path = tmp_path_factory.mktemp("metric")
    with FakeMLflow() as fake:
        info, _, _ = _logged_full(log, fake, tmp_path)
        metrics = fake.runs[info["run_id"]]["data"]["metrics"]
        m = metrics[which % len(metrics)]
        m["value"] = float(m["value"]) + bump
        with pytest.raises(reg.RegistryError, match="metric"):
            reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


def test_tampered_table_artifact_is_refused(log, reg, tmp_path, evidence_key):
    with FakeMLflow() as fake:
        info, _, _ = _logged_full(log, fake, tmp_path)
        fake.artifacts[(info["run_id"], "tables/core_per_question.json")] = b"[]"
        with pytest.raises(reg.RegistryError, match="artifact"):
            reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


def test_final_readback_window_left_finished_evidence_is_caught_by_registry(log, reg, tmp_path, evidence_key):
    # Simulate the window: run left FINISHED with release_evidence=true but a stored value wrong.
    with FakeMLflow() as fake:
        info, _, _ = _logged_full(log, fake, tmp_path)
        run = fake.runs[info["run_id"]]
        assert run["info"]["status"] == "FINISHED" and _tags(run)["release_evidence"] == "true"
        _set(run, "paired_verdict", "499/500 exact pairs")
        with pytest.raises(reg.RegistryError, match="tag"):
            reg.require_evidence_run(reg.Client(fake.uri), info["run_id"], "register a version")


def test_pinned_historical_hashes_match_saved_files(reg):
    pins = reg.HISTORICAL_EVIDENCE_RUNS
    assert set(pins) == {CHAMPION_RUN, BASELINE_RUN}
    full = Path.home() / "Documents/castellan-mvp-eval-results-9a29df58/full.json"
    if full.exists():
        assert pins[CHAMPION_RUN]["full.json"] == _hashlib.sha256(full.read_bytes()).hexdigest()
