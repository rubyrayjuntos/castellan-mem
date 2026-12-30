"""Real installed-wheel stage-4 proof; never targets a pre-existing database.

Run with the Python from a venv containing the built core wheel, outside the
checkout (no PYTHONPATH). Requires Docker. Captures only synthetic probe data;
credentials are generated in memory and never printed. All owned resources are
removed in finally. Output is JSON-lines suitable for a PR evidence attachment.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import uuid
from pathlib import Path


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def run(args, *, env=None, expected=0):
    result = subprocess.run(args, capture_output=True, text=True, env=env, timeout=900)
    if result.returncode != expected:
        # Commands never contain credentials; do not print raw daemon/driver errors.
        raise RuntimeError(f"command failed ({result.returncode}): {args[:3]}")
    return result


async def prove(config, snapshot, command):
    import psycopg

    from castellan_mem import (
        AuthorityPolicy,
        SchemaNotReady,
        open_castellan,
        record_turn,
        remember,
    )

    policy = AuthorityPolicy()
    caller = policy.issue_subject("stage4-proof")
    policy.grant(caller, owner="stage4-proof", scope="notes",
                 actions=("open", "remember", "record_turn"))
    kwargs = dict(config=config, policy=policy, caller=caller, version="0.1",
                  principal="stage4-proof", owner="stage4-proof", scope="notes")

    def connection():
        return psycopg.connect(host=config.host, port=config.port, user=config.user,
                               password=config.password.reveal(), dbname=config.database)

    baseline = snapshot("before_authorized_open")
    async with open_castellan(**kwargs) as handle:
        assert handle.is_open and handle._embedder is None
    assert snapshot("after_authorized_open") == baseline
    emit("authorized_open_no_mutation", equal=True)

    async with open_castellan(**kwargs) as handle:
        saved = await remember(handle, caller, text="Stage four proof note: the cobalt umbrella is in the garden shed.",
                               key="stage4-proof-note", source="stage4-proof", origin="probe",
                               at="2026-12-29T00:00:00Z")
        emit("remember", status=saved.status)
        assert saved.status == "durable"
        recorded = await record_turn(handle, caller, session_id="stage4-proof-session",
                                    user_content="Please remember that the cobalt umbrella belongs in the garden shed beside the wooden bench.",
                                    assistant_content="Recorded the cobalt umbrella location beside the wooden bench in the garden shed.")
        assert recorded.status == "admitted", recorded
        emit("record_turn", status=recorded.status)
        closed = await handle.close(15)
        assert closed.status == "complete", closed
        emit("close", status=closed.status, pending_writes=closed.pending_writes)
    with connection() as conn:
        memories = conn.execute("SELECT count(*) FROM memory_entries WHERE agent_identity = %s", ("stage4-proof",)).fetchone()[0]
        turns = conn.execute("SELECT count(*) FROM conversations WHERE agent_identity = %s", ("stage4-proof",)).fetchone()[0]
        assert memories >= 1 and turns >= 1
        emit("durable_rows", memory_entries=memories, conversations=turns,
             embedding="unconfigured: NULL vectors; model-free lifecycle proof")

    baseline = snapshot("before_repeated_create_upgrade")
    for operation in ("create", "create", "upgrade", "upgrade", "check"):
        command(operation)
        assert snapshot("after_" + operation) == baseline
    emit("repeat_create_upgrade_check_noop", equal=True)

    with connection() as conn:
        saved_history = conn.execute("DELETE FROM migration_history WHERE version = 'V30' RETURNING *").fetchone()
        assert saved_history is not None
    baseline = snapshot("missing_migration_before_open")
    try:
        async with open_castellan(**kwargs):
            raise AssertionError("opened with missing migration")
    except SchemaNotReady as exc:
        assert "V30" in str(exc) and "castellan-mem db upgrade" in str(exc)
        emit("missing_migration_refused", error=str(exc))
    assert snapshot("missing_migration_after_open") == baseline
    command("check", expected=2)
    assert snapshot("missing_migration_after_check") == baseline
    emit("missing_migration_no_repair", equal=True)
    # Restore the removed history through the explicit canonical upgrade path.
    command("upgrade")
    command("check")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, choices=(5473, 5474), default=5473)
    args = parser.parse_args()
    import castellan_mem
    from castellan_mem import CastellanConfig

    source = Path(castellan_mem.__file__).resolve()
    assert "site-packages" in source.parts, "must run against installed wheel, not source"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", args.port))
    name = "castellan-mem-stage4-proof-" + uuid.uuid4().hex[:12]
    volume = name + "-data"
    image = name + ":local"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["CASTELLAN_PG_PASSWORD"] = secrets.token_urlsafe(32)
    config = CastellanConfig.from_environment(env, port=args.port, user="castellan", database="castellan_mem")
    # Keep even the built image unique; invoke the installed CLI main unchanged
    # except for its Docker image constant. No shared image tag is overwritten.
    launcher = "import sys; from castellan_mem import db_cli; db_cli.IMAGE = sys.argv.pop(1); sys.exit(db_cli.main())"

    def command(operation, *, expected=0):
        cli_args = ["db", operation, "--port", str(args.port)]
        if operation == "setup":
            cli_args += ["--container", name, "--volume", volume]
        result = run([sys.executable, "-I", "-c", launcher, image, *cli_args], env=env, expected=expected)
        emit("cli", command=operation, exit_code=result.returncode,
             stdout=result.stdout.strip(), stderr=result.stderr.strip())

    def snapshot(label):
        digests = {}
        for kind, flag in (("schema", "--schema-only"), ("data", "--data-only")):
            output = run(["docker", "exec", name, "pg_dump", "-U", "castellan", "-d", "castellan_mem", flag]).stdout
            # PostgreSQL random psql \restrict tokens are dump wrapper noise,
            # not schema/data. Everything else, including sequences, is compared.
            normalized = "\n".join(line for line in output.splitlines()
                                   if not line.startswith(("\\restrict ", "\\unrestrict ")))
            digests[kind] = hashlib.sha256(normalized.encode()).hexdigest()
        history = run(["docker", "exec", name, "psql", "-U", "castellan", "-d", "castellan_mem", "-At", "-c",
                       "SELECT row_to_json(h) FROM (SELECT * FROM migration_history ORDER BY version) h"]).stdout
        digests["migration_history"] = hashlib.sha256(history.encode()).hexdigest()
        emit("snapshot", label=label, sha256=digests)
        return digests

    # Refuse an existing name rather than ever destroying something we adopted.
    assert not run(["docker", "container", "ls", "-a", "--filter", "name=" + name, "--format", "{{.Names}}"] ).stdout.strip()
    assert not run(["docker", "volume", "ls", "--filter", "name=" + volume, "--format", "{{.Name}}"] ).stdout.strip()
    emit("start", installed_core=str(source), container=name, volume=volume, image=image, port=args.port)
    try:
        command("setup")
        asyncio.run(prove(config, snapshot, command))
        emit("proof", status="PASS")
    finally:
        # Names were freshly generated and checked absent before setup.
        for kind, action in (("container", ["rm", "-f", name]), ("volume", ["volume", "rm", volume]), ("image", ["image", "rm", image])):
            result = subprocess.run(["docker", *action], capture_output=True, text=True, timeout=120)
            emit("cleanup", resource=kind, exit_code=result.returncode)
        remaining_containers = run(["docker", "container", "ls", "-a", "--filter", "name=" + name, "--format", "{{.Names}}"] ).stdout.strip()
        remaining_volumes = run(["docker", "volume", "ls", "--filter", "name=" + volume, "--format", "{{.Name}}"] ).stdout.strip()
        assert not remaining_containers and not remaining_volumes
        emit("cleanup_verified", container_absent=True, volume_absent=True)


if __name__ == "__main__":
    main()
