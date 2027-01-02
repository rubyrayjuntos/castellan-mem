#!/usr/bin/env python3
"""Real-package #353 proof, never an installed-profile or gateway operation.

Use Python 3.11--3.13 and an already cached fastembed model, for example::

    python3.13 scripts/prove_hermes_adapter.py --model-cache /path/to/models

The cache must contain models--nomic-ai--nomic-embed-text-v1.5. Only that
public model is copied; downloads and paid model calls are disabled. Wheels,
venvs, HOME, profile, evidence logs and database resources are disposable.
The default host is the published hermes-agent==0.19.0 contract. An explicit
--host-spec may test another real package (e.g. a pinned v1.1.2 source).
Evidence is retained below TMPDIR, including failure and cleanup events.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PORTS = frozenset({5450, 5452, 5461})
MODEL = "models--nomic-ai--nomic-embed-text-v1.5"
TEXT = "The cobalt umbrella is stored in the garden shed beside the wooden bench."
ANSWER = "Understood: the cobalt umbrella is in the garden shed beside the wooden bench."
NOTE = "The saffron notebook is in the workshop drawer."
KEEP_NOTE = "The violet thermos is on the pantry shelf."
DB = "castellan_adapter_proof"


def emit(event: str, **fields) -> None:
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535 or port in FORBIDDEN_PORTS:
        raise ValueError("disposable nonreserved loopback port required")
    return port


def assert_owned(path: Path, work: Path) -> Path:
    """Every write/remove target must belong to this run, with no symlink escape."""
    path, work = path.resolve(), work.resolve()
    if path == work or work not in path.parents:
        raise ValueError("target is outside this run's disposable directory")
    return path


def clean_env(work: Path) -> dict[str, str]:
    """Allowlist, not a copy: no installed profile, DSN, API key or gateway state."""
    home = work / "home"
    home.mkdir(exist_ok=True)
    tmp = work / "tmp"
    tmp.mkdir(exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home), "HERMES_HOME": str(home / ".hermes"),
        "TMPDIR": str(tmp), "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1", "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "TOKENIZERS_PARALLELISM": "false", "OMP_NUM_THREADS": "2",
    }


def profile_fingerprint(home: Path) -> dict:
    """Hash non-secret stable profile surfaces, never opening credentials.

    This is read-only. Logs, sessions and runtime databases are intentionally
    outside this assertion because the user's running Hermes may update them.
    Names and contents are not emitted. Symlinks are hashed, never followed.
    """
    digest = hashlib.sha256()
    count = 0
    roots = [home]
    profiles = home / "profiles"
    if profiles.is_dir() and not profiles.is_symlink():
        roots.extend(sorted(p for p in profiles.iterdir() if p.is_dir() and not p.is_symlink()))
    for root in roots:
        candidates = [root / name for name in ("config.yaml", "castellan.yaml")]
        for name in ("plugins", "memories"):
            directory = root / name
            if directory.is_dir() and not directory.is_symlink():
                for parent, dirs, files in os.walk(directory, followlinks=False):
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules", ".git", "venv", ".venv"})
                    candidates.extend(Path(parent) / f for f in sorted(files)
                                      if f.endswith((".py", ".yaml", ".yml", ".md", ".json", ".toml"))
                                      and not any(s in f.lower() for s in ("auth", "secret", "credential", "token", "key")))
        for path in sorted(set(candidates)):
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(mode):
                value = os.readlink(path).encode()
            elif stat.S_ISREG(mode):
                value = path.read_bytes()
            else:
                continue
            digest.update(str(path.relative_to(home)).encode() + b"\0")
            digest.update(hashlib.sha256(value).digest())
            count += 1
    return {"sha256": digest.hexdigest(), "files": count,
            "coverage": "config, adapter config, nonsecret plugin source/manifests, memories; no credentials, runtime state or symlink traversal"}


class Runner:
    def __init__(self, work: Path, env: dict[str, str]):
        self.work, self.env, self.sequence = work, env, 0
        self.redact: list[str] = []

    def run(self, label: str, argv: list[str], *, timeout: int = 900, check: bool = True) -> str:
        self.sequence += 1
        result = subprocess.run(argv, cwd=self.work, env=self.env, capture_output=True,
                                text=True, timeout=timeout)
        output = result.stdout + "\n" + result.stderr
        for value in self.redact:
            output = output.replace(value, "<disposable-secret-redacted>")
        log = assert_owned(self.work / f"{self.sequence:02d}-{label}.log", self.work)
        log.write_text(output, encoding="utf-8")
        emit("command", stage=label, exit_code=result.returncode, log=str(log))
        if check and result.returncode:
            raise RuntimeError(f"{label} failed with exit {result.returncode}; see redacted evidence log")
        return result.stdout.strip()


def build_wheels(run: Runner, python: str) -> tuple[Path, Path]:
    work = run.work
    builder = work / "builder"
    run.run("build-venv", [python, "-I", "-m", "venv", str(builder)])
    py = str(builder / "bin/python")
    run.run("build-dependencies", [py, "-I", "-m", "pip", "install", "build"])
    core_source = work / "core-source"
    run.run("stage-core", [py, "-I", str(ROOT / "packaging/build_core.py"), "--output", str(core_source)])
    wheels = work / "wheels"
    run.run("build-core", [py, "-I", "-m", "build", "--wheel", "--outdir", str(wheels), str(core_source)])
    # Independent stage-3 source project, with no generated assets in the checkout.
    adapter_source = work / "adapter-source"
    if not (ROOT / "packaging/hermes/pyproject.toml").is_file():
        raise RuntimeError("adapter packaging/hermes/pyproject.toml is not yet available; core wheel built, adapter proof blocked")
    shutil.copytree(ROOT / "packaging/hermes", adapter_source)
    shutil.copytree(ROOT / "src/castellan_hermes", adapter_source / "src/castellan_hermes",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    run.run("build-adapter", [py, "-I", "-m", "build", "--wheel", "--outdir", str(wheels), str(adapter_source)])
    core, = wheels.glob("castellan_mem-*.whl")
    adapter, = wheels.glob("castellan_hermes-*.whl")
    for wheel in (core, adapter):
        emit("wheel", name=wheel.name, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    return core, adapter


def copy_model(source: Path, work: Path) -> Path:
    source = source.expanduser().resolve()
    # Only the public model subtree is read; no profile config or credentials.
    model = source if source.name == MODEL else source / MODEL
    if not model.is_dir() or not list(model.glob("snapshots/*/onnx/model.onnx")):
        raise ValueError("cached nomic fastembed model missing; refusing download or fake embeddings")
    target = assert_owned(work / "model-cache" / MODEL, work)
    shutil.copytree(model, target, symlinks=False)
    return target.parent


def worker(operation: str, port: int) -> None:
    """Executed with -I from the installed host venv, never checkout imports."""
    import importlib.metadata as md
    import re

    import psycopg
    import yaml
    from agent.memory_manager import MemoryManager
    from plugins.memory import load_memory_provider

    import castellan_hermes
    import castellan_mem

    validate_port(port)
    assert sys.flags.isolated
    work = Path(os.environ["HOME"]).resolve().parent
    assert work.name.startswith("hermes-adapter-proof-")
    assert Path(__file__).resolve().parent == work, "worker must be the disposable proof copy"
    marker = json.loads((work / "ownership.json").read_text())
    assert marker["port"] == port and marker["database"] == DB
    for module in (castellan_mem, castellan_hermes):
        assert "site-packages" in Path(module.__file__).resolve().parts
    home = Path(os.environ["HERMES_HOME"])
    assert home.is_absolute() and Path(os.environ["HOME"]) in home.parents
    config = yaml.safe_load((home / "castellan.yaml").read_text())
    assert config["core"]["host"] == "127.0.0.1"
    assert config["core"]["port"] == port
    assert config["core"]["database"] == DB

    def rows():
        with psycopg.connect(host="127.0.0.1", port=port, dbname=DB,
                             user="castellan", password=os.environ["CASTELLAN_PG_PASSWORD"]) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*), count(*) FILTER (WHERE embedding IS NOT NULL) FROM conversations")
                turns, vectors = cur.fetchone()
                cur.execute("SELECT count(*) FROM memory_entries")
                notes, = cur.fetchone()
                cur.execute("SELECT count(*) FROM (SELECT agent_identity, session_id, role, md5(content) FROM conversations GROUP BY 1,2,3,4 HAVING count(*) > 1) AS duplicates")
                duplicates, = cur.fetchone()
                cur.execute("SELECT count(*) FROM (SELECT agent_identity, target, md5(content) FROM memory_entries GROUP BY 1,2,3 HAVING count(*) > 1) AS duplicates")
                note_duplicates, = cur.fetchone()
                return dict(turns=turns, embedded_turns=vectors, notes=notes,
                            duplicate_turn_groups=duplicates, duplicate_note_groups=note_duplicates)

    def tool(manager, name, args):
        value = manager.handle_tool_call(name, args, agent_identity="adapter-proof", hermes_home=str(home))
        assert isinstance(value, str), type(value).__name__
        assert "\"error\"" not in value.lower(), f"{name} returned error"
        return value

    if operation == "refused":
        castellan_hermes.CastellanMemoryProvider().save_config({"remove_memory": False}, str(home))
    manager = MemoryManager()
    provider = load_memory_provider("castellan")
    assert provider is not None, "real host plugin discovery did not find installed adapter"
    manager.add_provider(provider)
    manager.initialize_all(session_id="adapter-proof-session", hermes_home=str(home), agent_identity="adapter-proof")
    emit("host", version=md.version("hermes-agent"), operation=operation,
         pid=os.getpid(), installed_adapter=md.version("castellan-hermes"), installed_core=md.version("castellan-mem"))
    before = rows()
    try:
        if operation == "talk":
            import threading
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

            from run_agent import AIAgent

            requests = []

            class ScriptedModel(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    requests.append(request)
                    message = {"role": "assistant", "content": ANSWER}
                    payload = {"id": "local-proof", "object": "chat.completion", "created": 1,
                               "model": "scripted-local", "choices": [{"index": 0, "message": message,
                               "finish_reason": "stop"}], "usage": {"prompt_tokens": 100,
                               "completion_tokens": 20, "total_tokens": 120}}
                    if request.get("stream"):
                        chunk = {"id": "local-proof", "object": "chat.completion.chunk", "created": 1,
                                 "model": "scripted-local", "choices": [{"index": 0,
                                 "delta": message, "finish_reason": None}]}
                        body = ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()
                        content_type = "text/event-stream"
                    else:
                        body = json.dumps(payload).encode()
                        content_type = "application/json"
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
            validate_port(server.server_port)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                agent = AIAgent(base_url=f"http://127.0.0.1:{server.server_port}/v1",
                                api_key="local-scripted-not-a-secret", provider="custom",
                                api_mode="chat_completions", model="scripted-local",
                                session_id="adapter-proof-session", memory_manager=manager,
                                enabled_toolsets=[], skip_context_files=True,
                                skip_background_review=True, quiet_mode=True,
                                max_iterations=2, cwd=str(work),
                                ephemeral_system_prompt="Answer this disposable memory test concisely.")
                answer = agent.chat(TEXT)
                assert answer == ANSWER and requests, "real agent did not complete local scripted chat"
                assert any(TEXT in str(r.get("messages")) for r in requests)
                emit("scripted_chat", real_agent=True, local_http_requests=len(requests),
                     response_matched=True, external_model_calls=0)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
            deadline = time.monotonic() + 120
            while rows()["turns"] < before["turns"] + 2:
                if time.monotonic() >= deadline:
                    raise RuntimeError("host turn write did not become durable within proof deadline")
                time.sleep(0.2)
            # Drain the actual host's background worker before checking durable rows.
            manager.shutdown_all()
            after = rows()
            assert after["turns"] == before["turns"] + 2, "host lost or duplicated exchange rows"
            assert after["embedded_turns"] == after["turns"], "real CPU embeddings missing"
            emit("talk", before=before, after=after, exchange="real AIAgent chat with deterministic local HTTP model; no external model completion")
            return
        # A cold ONNX model is loaded off the host thread. Exercise queue+consume,
        # retaining the fast per-call deadline rather than widening it for this proof.
        query = "Where is the cobalt umbrella?"
        manager.queue_prefetch_all(query, session_id="adapter-proof-session")
        deadline = time.monotonic() + 120
        context = ""
        while "cobalt umbrella" not in context.lower():
            context = manager.prefetch_all(query, session_id="adapter-proof-session")
            if time.monotonic() >= deadline:
                emit("recall_deadline", outcomes=provider.last_status)
                raise RuntimeError("restart recall missing saved conversation after cold-model deadline")
            time.sleep(0.2)
        search = tool(manager, "memory_search", {"query": "cobalt umbrella", "k": 5})
        assert "cobalt umbrella" in search.lower(), "memory_search missing conversation"
        # Parse the public rendered span grammar; conversations use bare ids.
        rendered = json.loads(search).get("result", "")
        refs = re.findall(r'<(?:span|pointer)\b[^>]*\bid="([0-9]+)"', rendered)
        assert refs, "memory_search returned no usable conversation reference"
        fetched = tool(manager, "memory_get", {"ids": [refs[0]]})
        assert "cobalt umbrella" in fetched.lower(), "memory_get missing named turn"
        emit("recall_tools", prompt_recall=True, memory_search=True, memory_get=True)
        if operation == "recall":
            assert rows() == before, "read-only recall changed durable row counts"
            emit("recall_read_only", before=before, after=rows())
            return
        if operation == "refused":
            manager.on_memory_write("remove", "memory", "", metadata={"previous_content": KEEP_NOTE})
            assert provider.last_status["mutate_memory"]["code"] == "remove_memory_disabled"
            manager.on_session_end([])
            assert rows() == before, "owner-disabled removal changed rows"
            for name in ("delete_spans", "compact_concepts"):
                refusal = json.loads(manager.handle_tool_call(name, {}, agent_identity="adapter-proof", hermes_home=str(home)))
                assert refusal.get("status") == "refused" or "error" in refusal
            emit("refusal", owner_disabled_remove=True, history_delete=True, maintenance=True,
                 before=before, after=rows())
            return
        if operation == "exercise":
            def note_count(text):
                with psycopg.connect(host="127.0.0.1", port=port, dbname=DB,
                                     user="castellan", password=os.environ["CASTELLAN_PG_PASSWORD"]) as conn:
                    return conn.execute("SELECT count(*) FROM memory_entries WHERE content = %s", (text,)).fetchone()[0]

            def await_note(text, expected):
                deadline = time.monotonic() + 60
                while note_count(text) != expected:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("durable named-note mutation timeout")
                    time.sleep(0.2)
                return rows()

            manager.on_memory_write("add", "memory", NOTE)
            manager.on_memory_write("add", "memory", KEEP_NOTE)
            await_note(NOTE, 1)
            added = await_note(KEEP_NOTE, 1)
            assert added["notes"] == before["notes"] + 2, "notes were not durably added"
            manager.on_memory_write("replace", "memory", NOTE + " Revised.", metadata={"old_text": NOTE})
            replaced = await_note(NOTE + " Revised.", 1)
            assert note_count(NOTE) == 0
            assert replaced["notes"] == added["notes"], "note replacement duplicated a row"
            manager.on_memory_write("remove", "memory", NOTE + " Revised.")
            removed = await_note(NOTE + " Revised.", 0)
            assert removed["notes"] == before["notes"] + 1, "named note removal count mismatch"
            remaining = tool(manager, "memory_search", {"query": "violet thermos", "k": 10})
            assert "violet thermos" in remaining.lower(), "removal deleted unrelated note"
            assert "saffron notebook" not in remaining.lower(), "removed note remains retrievable"
            manager.on_session_end([{"role": "user", "content": TEXT}, {"role": "assistant", "content": ANSWER}])
            manager.on_session_switch("adapter-proof-next", parent_session_id="adapter-proof-session")
            manager.on_turn_start(1, "Where is the cobalt umbrella?")
            switched = manager.prefetch_all("cobalt umbrella", session_id="adapter-proof-next")
            assert "cobalt umbrella" in switched.lower(), "session switch lost durable recall"
            after = rows()
            assert after["turns"] == before["turns"], "session end/switch duplicated conversation"
            assert after["duplicate_turn_groups"] == after["duplicate_note_groups"] == 0
            emit("notes_session", before=before, added=added, replaced=replaced, removed=removed, after=after,
                 named_removal_only=True, session_end=True, session_switch=True)
    finally:
        manager.shutdown_all()
        if operation == "refused":
            provider.save_config({"remove_memory": True}, str(home))


def prove(args) -> Path:
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        raise RuntimeError("Hermes 0.19.0 requires Python 3.11--3.13; invoke with python3.13 or python3.12")
    candidate = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    if args.candidate_sha and args.candidate_sha != candidate:
        raise RuntimeError("candidate SHA does not match checkout HEAD")
    if subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True).strip():
        raise RuntimeError("committed clean candidate required for installed proof")
    base = Path(os.environ.get("TMPDIR", str(Path.home() / ".hermes/cache/scratch"))).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="hermes-adapter-proof-", dir=base))
    work.chmod(0o700)
    actual_home = Path.home() / ".hermes"
    before = profile_fingerprint(actual_home)
    env = clean_env(work)
    run = Runner(work, env)
    password = secrets.token_urlsafe(32)
    run.redact.append(password)
    env["CASTELLAN_PG_PASSWORD"] = password
    env["POSTGRES_PASSWORD"] = password
    name = "castellan-adapter-proof-" + uuid.uuid4().hex[:12]
    image = name + ":local"
    volume = name + "-data"
    created = {"image": False, "volume": False, "container": False}
    emit("start", evidence=str(work), host_spec=args.host_spec, candidate_sha=candidate, profile_baseline=before)
    try:
        model_cache = copy_model(args.model_cache, work)
        core, adapter = build_wheels(run, sys.executable)
        venv = work / "host"
        run.run("host-venv", [sys.executable, "-I", "-m", "venv", str(venv)])
        py = str(venv / "bin/python")
        # Recent Hermes deliberately refuses host wheel builds; use its documented
        # development install for a pinned host checkout. Core/adapter are ALWAYS wheels.
        host = ["-e", args.host_spec] if Path(args.host_spec).is_dir() else [args.host_spec]
        run.run("install-real-packages", [py, "-I", "-m", "pip", "install", *host, str(core), str(adapter),
            "ruamel.yaml", "rich", "httpx", "fire", "platformdirs", "jinja2",
            "prompt-toolkit", "croniter", "snowballstemmer", "tomli-w", "psutil"])
        run.run("dependency-check", [py, "-I", "-m", "pip", "check"])
        run.run("host-safety-contract", [py, "-I", "-c",
            "from castellan_hermes import CastellanMemoryProvider; "
            "p=CastellanMemoryProvider(); assert p.is_available(), p.unavailable_reason(); "
            "print('required real host safety contracts available')"])
        bundle = run.run("locate-core-bundle", [py, "-I", "-c", "import castellan_mem; from pathlib import Path; print(Path(castellan_mem.__file__).parent / '_bundle/docker')"])
        run.run("docker-build", ["docker", "build", "--tag", image, bundle])
        created["image"] = True
        run.run("docker-volume", ["docker", "volume", "create", volume])
        created["volume"] = True
        run.run("docker-start", ["docker", "run", "--detach", "--name", name,
                                 "--publish", "127.0.0.1::5432", "--mount",
                                 f"type=volume,source={volume},target=/var/lib/postgresql/data",
                                 "--env", "POSTGRES_USER=castellan", "--env", "POSTGRES_DB=postgres",
                                 "--env", "POSTGRES_PASSWORD", image])
        created["container"] = True
        binding = json.loads(run.run("docker-port", ["docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", name]))["5432/tcp"]
        assert len(binding) == 1 and binding[0]["HostIp"] == "127.0.0.1"
        port = validate_port(int(binding[0]["HostPort"]))
        (work / "ownership.json").write_text(json.dumps({"port": port, "database": DB, "container": name}))
        emit("disposable_database", port=port, container=name, volume=volume)
        deadline = time.monotonic() + 90
        while True:
            ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "castellan", "-d", "postgres"],
                                   cwd=work, env=env, capture_output=True, timeout=10)
            if ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("disposable database readiness timeout")
            time.sleep(1)
        for operation in ("create", "upgrade", "check"):
            run.run("core-db-" + operation, [str(venv / "bin/castellan-mem"), "db", operation,
                                            "--port", str(port), "--database", DB])
        home = Path(env["HERMES_HOME"])
        home.mkdir(parents=True, exist_ok=True)
        # Seed a previous built-in provider; the actual adapter installer must restore it.
        (home / "config.yaml").write_text("memory:\n  provider: builtin\n  memory_enabled: true\n")
        (home / ".env").write_text("CASTELLAN_PG_PASSWORD=" + password + "\n")
        (home / ".env").chmod(0o600)
        (home / "castellan.yaml").write_text(json.dumps({
            "owner": "adapter-proof", "scope": "memory", "tiered_injection_enabled": True,
            "core": {"host": "127.0.0.1", "port": port, "user": "castellan", "database": DB,
                     "embed_cache_dir": str(model_cache)}}))
        proof = work / "proof.py"
        shutil.copy2(Path(__file__), proof)
        # Product install/uninstall, not a proof-local implementation of them.
        driver = work / "hermes_adapter_profile.py"
        shutil.copy2(ROOT / "scripts/hermes_adapter_profile.py", driver)
        cli = [py, "-I", str(driver), "--sandbox-root", str(work)]
        run.run("adapter-install", [*cli, "install", "--hermes-home", str(home)])
        events = []
        for operation in ("talk", "recall", "exercise", "refused"):
            output = run.run("host-" + operation, [py, "-I", str(proof), "--worker", operation, "--port", str(port)])
            for line in output.splitlines():
                if line.startswith("{"):
                    event = json.loads(line)
                    events.append(event)
                    emit("worker_evidence", evidence=event)
        pids = [e["pid"] for e in events if e.get("event") == "host"]
        assert len(pids) == 4 and len(set(pids)) == 4
        # Reinstall exactly the tested artifact as an idempotent package upgrade.
        # This does not claim coverage of upgrading from a historical release.
        run.run("package-reinstall", [py, "-I", "-m", "pip", "install", "--no-deps", "--force-reinstall", str(adapter)])
        run.run("adapter-reinstall", [*cli, "install", "--hermes-home", str(home)])
        output = run.run("host-recall-after-upgrade", [py, "-I", str(proof), "--worker", "recall", "--port", str(port)])
        upgraded = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        durable = next(e["after"] for e in events if e.get("event") == "notes_session")
        assert next(e["after"] for e in upgraded if e.get("event") == "recall_read_only") == durable
        emit("upgrade_no_duplicates", rows=durable, unchanged=True)
        run.run("adapter-uninstall", [*cli, "uninstall", "--hermes-home", str(home)])
        restored = run.run("verify-restored-provider", [py, "-I", "-c",
            "import os,yaml; from pathlib import Path; h=Path(os.environ['HERMES_HOME']); "
            "assert yaml.safe_load((h/'config.yaml').read_text())['memory']['provider']=='builtin'; "
            "assert not (h/'plugins/castellan').exists(); print('previous provider restored; adapter shim removed')"])
        emit("restoration", restored=restored, package_upgrade="same-version wheel reinstall; not historical migration")
        return work
    finally:
        clean = True
        for kind, command in (("container", ["docker", "rm", "-f", name]),
                              ("volume", ["docker", "volume", "rm", volume]),
                              ("image", ["docker", "image", "rm", image])):
            if created[kind]:
                try:
                    run.run("cleanup-" + kind, command)
                    resource = name if kind == "container" else volume if kind == "volume" else image
                    inspection = subprocess.run(["docker", kind, "inspect", resource],
                                                cwd=work, env=env, capture_output=True, timeout=30)
                    if inspection.returncode == 0:
                        raise RuntimeError("disposable resource still exists")
                    emit("cleanup_verified", resource=kind, absent=True)
                except Exception:
                    clean = False
                    emit("cleanup_failure", resource=kind)
        after = profile_fingerprint(actual_home)
        unchanged = before == after
        emit("profile_integrity", before=before, after=after, unchanged=unchanged)
        emit("cleanup", resources_removed=clean, evidence_retained=str(work))
        if not unchanged or not clean:
            raise RuntimeError("profile integrity or disposable cleanup check failed")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-cache", type=Path)
    parser.add_argument("--host-spec", default="hermes-agent==0.19.0")
    parser.add_argument("--candidate-sha", help="Require the exact clean committed source revision")
    parser.add_argument("--worker", choices=("talk", "recall", "exercise", "refused"), help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.worker:
            if not args.port:
                parser.error("worker requires an allocated disposable port")
            worker(args.worker, validate_port(args.port))
        else:
            if not args.model_cache:
                parser.error("--model-cache is required; no model downloads or fake-only acceptance")
            work = prove(args)
            emit("result", status="PASS", different_host_processes=True, paid_model_calls=0,
                 real_embeddings="cached CPU fastembed", evidence=str(work))
    except Exception as exc:
        # No config object, environment or connection exception is printed.
        emit("result", status="FAIL", error_type=type(exc).__name__,
             reason=str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "see redacted command log")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
