"""Installed core-only wheel restart regression, run by the clean-venv CI gate.

Run with the fresh core venv's Python and -I, outside the checkout. Docker
resources are unique and disposable; the installed CLI creates/upgrades/checks
its own database. No Hermes configuration or repository imports are used.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

TEXT = "The cobalt umbrella is stored in the garden shed beside the wooden bench."
KEY = "clean-install-umbrella"


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def run(argv, *, env=None):
    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=900)
    if result.returncode:
        # Driver/daemon errors may contain credentials. Do not expose them.
        raise RuntimeError(f"proof command failed ({result.returncode}): {argv[:3]}")
    return result.stdout.strip()


def isolation():
    import castellan_mem

    installed = Path(castellan_mem.__file__).resolve()
    assert "site-packages" in installed.parts, installed
    assert sys.flags.isolated, "invoke with python -I"
    for package in ("hermes_librarian", "hermes_memory", "hermes_cli"):
        assert importlib.util.find_spec(package) is None, package
        try:
            __import__(package)
        except ModuleNotFoundError as exc:
            assert exc.name == package
        else:
            raise AssertionError(f"{package} unexpectedly importable")
    distributions = sorted((d.metadata["Name"], d.version)
                           for d in importlib.metadata.distributions())
    names = {name.lower().replace("_", "-") for name, _ in distributions}
    assert "castellan-mem" in names
    assert not names.intersection({"hermes-librarian", "hermes-memory", "hermes-agent"})
    emit("isolation", installed_core=str(installed), distributions=distributions,
         adapter_import="ModuleNotFoundError", isolated=True, cwd=os.getcwd())
    return installed


async def worker(operation, port):
    from castellan_mem import AuthorityPolicy, CastellanConfig, open_castellan, recall, remember

    isolation()
    config = CastellanConfig.from_environment(os.environ, port=port,
                                              user="castellan", database="castellan_clean_eval")
    policy = AuthorityPolicy()
    caller = policy.issue_subject("clean-install")
    policy.grant(caller, owner="clean-install", scope="notes",
                 actions=("open", "remember", "recall"))
    async with open_castellan(config=config, policy=policy, caller=caller,
                              version="0.1", principal="clean-install",
                              owner="clean-install", scope="notes") as handle:
        if operation == "save":
            result = await remember(handle, caller, key=KEY, source="regression",
                                    origin="probe", text=TEXT, at="2026-12-29T00:00:00Z")
            assert result.status == "durable", result
            emit("save", pid=os.getpid(), status=result.status, ref=result.ref, text=TEXT)
        else:
            result = await recall(handle, caller, query="cobalt umbrella", max_items=10,
                                  max_bytes=4096)
            assert result.status == "ok", result
            assert len(result.items) == 1, result
            item = result.items[0]
            assert item.text == TEXT, item
            emit("recall", pid=os.getpid(), status=result.status, ref=item.ref, text=item.text,
                 embedding="unconfigured; model-free lexical recall, not embedding coverage")


def prove(port):
    installed = isolation()
    # Fixed allowlist cannot be overridden with a production DSN or protected port.
    assert port in (5473, 5474)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
    name = "castellan-mem-clean-proof-" + uuid.uuid4().hex[:12]
    volume = name + "-data"
    image = name + ":local"
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["CASTELLAN_PG_PASSWORD"] = secrets.token_urlsafe(32)
    env["POSTGRES_PASSWORD"] = env["CASTELLAN_PG_PASSWORD"]
    # The parent clean-wheel harness supplies a disposable HOME. Refuse any
    # pre-existing Hermes state rather than reading it.
    assert not (Path(env["HOME"]) / ".hermes").exists()
    assert not run(["docker", "container", "ls", "-a", "--filter", "name=" + name,
                    "--format", "{{.Names}}"])
    assert not run(["docker", "volume", "ls", "--filter", "name=" + volume,
                    "--format", "{{.Name}}"])
    cli = str(Path(sys.executable).parent / "castellan-mem")
    emit("start", container=name, volume=volume, image=image, port=port, cli=cli)
    try:
        # Server binaries come from the installed wheel; database provisioning
        # goes through the actual installed console entry point, unchanged.
        run(["docker", "build", "--tag", image, str(installed.parent / "_bundle" / "docker")])
        run(["docker", "volume", "create", volume])
        run(["docker", "run", "--detach", "--name", name,
             "--publish", f"127.0.0.1:{port}:5432", "--mount",
             f"type=volume,source={volume},target=/var/lib/postgresql/data",
             "--env", "POSTGRES_USER=castellan", "--env", "POSTGRES_DB=postgres",
             "--env", "POSTGRES_PASSWORD", image], env=env)
        deadline = time.monotonic() + 90
        while True:
            # TCP excludes the socket-only temporary server used by initdb.
            ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1",
                                    "-U", "castellan", "-d", "postgres"], capture_output=True, timeout=10)
            if ready.returncode == 0:
                break
            assert time.monotonic() < deadline, "disposable PostgreSQL readiness timeout"
            time.sleep(1)
        for operation in ("create", "upgrade", "check"):
            output = run([cli, "db", operation, "--port", str(port),
                          "--database", "castellan_clean_eval"], env=env)
            emit("cli", operation=operation, exit_code=0, stdout=output)
        events = []
        for operation in ("save", "recall"):
            output = run([sys.executable, "-I", str(Path(__file__).resolve()),
                          "--worker", operation, "--port", str(port)], env=env)
            print(output, flush=True)
            events.append(next(json.loads(line) for line in output.splitlines()
                               if json.loads(line)["event"] == operation))
        saved, recalled = events
        assert saved["pid"] != recalled["pid"]
        assert saved["ref"] == recalled["ref"]
        assert saved["text"] == recalled["text"] == TEXT
        emit("restart_round_trip", status="PASS", different_processes=True,
             same_ref=True, same_text=True)
    finally:
        for resource, args in (("container", ["rm", "-f", name]),
                               ("volume", ["volume", "rm", volume]),
                               ("image", ["image", "rm", image])):
            result = subprocess.run(["docker", *args], capture_output=True, timeout=120)
            emit("cleanup", resource=resource, exit_code=result.returncode)
        assert not run(["docker", "container", "ls", "-a", "--filter", "name=" + name,
                        "--format", "{{.Names}}"])
        assert not run(["docker", "volume", "ls", "--filter", "name=" + volume,
                        "--format", "{{.Name}}"])
        assert not run(["docker", "image", "ls", image, "--format", "{{.ID}}"])
        emit("cleanup_verified", container_absent=True, volume_absent=True, image_absent=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, choices=(5473, 5474), default=5474)
    parser.add_argument("--worker", choices=("save", "recall"))
    args = parser.parse_args()
    if args.worker:
        asyncio.run(worker(args.worker, args.port))
    else:
        prove(args.port)


if __name__ == "__main__":
    main()
