"""Explicit, core-owned PostgreSQL provisioning. Importing this module is inert.

Only ``main`` reads the credential environment variable. No host config, home,
.env, plugin registration or setup marker is read or written. Runtime open
remains a separate authorized, non-migrating path.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

from .config import CREDENTIAL_ENV_VAR, CastellanConfig
from .errors import ConfigError
from .schema import missing_required

DEFAULT_PORT = 5473
PROTECTED_PORTS = frozenset({5450, 5452, 5461})
CONTAINER = "castellan-mem-postgres"
VOLUME = "castellan-mem-pgdata"
IMAGE = "castellan-mem-postgres:local"
OWNER_LABEL = "org.castellan.mem.owner"
OWNER_VALUE = "castellan-mem-db-v1"


class CLIError(RuntimeError):
    """Sanitized operator-facing failure; never includes a driver/daemon error."""


def _resource(relative: str) -> Path:
    package = Path(__file__).resolve().parent
    bundle = package / "_bundle"
    # An installed bundle is authoritative; never fall back to another checkout.
    root = bundle if bundle.is_dir() else package.parents[1]
    path = root / relative
    if not path.exists():
        raise CLIError(f"core runtime resource missing: {relative}; reinstall castellan-mem")
    return path


def _validate_target(config: CastellanConfig) -> None:
    if config.port in PROTECTED_PORTS:
        raise CLIError("protected database port refused (5450, 5452, 5461)")


def _connect(config: CastellanConfig, *, autocommit: bool = False):
    import psycopg

    _validate_target(config)
    return psycopg.connect(
        host=config.host, port=config.port, user=config.user,
        password=config.password.reveal(), dbname=config.database,
        application_name="castellan-mem-db", connect_timeout=10,
        options="-c statement_timeout=60000", autocommit=autocommit,
    )


def create_database(config: CastellanConfig) -> None:
    """Create the selected database only; never drops or alters an existing DB.

    The supplied user must already exist and have CREATEDB. Identifiers are
    quoted by psycopg, not interpolated. PostgreSQL serializes concurrent
    creates; a duplicate caused by a racing creator is safe to accept.
    """
    import psycopg
    from psycopg import sql

    _validate_target(config)
    if config.database in {"postgres", "template0", "template1"}:
        raise CLIError("a system database cannot be a core database")
    with _connect(replace(config, database="postgres"), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (config.database,))
            if cur.fetchone() is None:
                try:
                    cur.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(config.database), sql.Identifier(config.user)))
                except psycopg.errors.DuplicateDatabase:
                    pass


def _migration_runner():
    spec = importlib.util.spec_from_file_location(
        "_castellan_migration_runner", _resource("scripts/migrate.py"))
    if spec is None or spec.loader is None:
        raise CLIError("core migration runner unavailable; reinstall castellan-mem")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _require_extensions(config: CastellanConfig) -> None:
    """Reject unavailable extension binaries before any migration writes."""
    with _connect(config) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT name FROM pg_available_extensions WHERE name IN ('age', 'vector')")
            available = {row[0] for row in cur.fetchall()}
    missing = sorted({'age', 'vector'} - available)
    if missing:
        raise CLIError("missing PostgreSQL extensions: " + ", ".join(missing) +
                       "; install Apache AGE and pgvector on the server before upgrading")


def upgrade_database(config: CastellanConfig) -> None:
    """Use the canonical advisory-locked, checksum-verified migration runner."""
    from psycopg.conninfo import make_conninfo

    _validate_target(config)
    _require_extensions(config)
    runner = _migration_runner()
    dsn = make_conninfo(
        host=config.host, port=config.port, user=config.user,
        password=config.password.reveal(), dbname=config.database,
        application_name="castellan-mem-db", connect_timeout=10,
    )
    # The existing script reports raw driver errors. Keep those private: even
    # exception text/tracebacks can contain DSNs, SQL data or credentials.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = runner.main(["--dsn", dsn, "--migrations-dir", str(_resource("sql/migrations"))])
    if result != 0:
        raise CLIError("core migration failed; verify database permissions, extensions and migration checksums")
    check_database(config)


def check_database(config: CastellanConfig) -> None:
    """Read-only head/checksum and V10 column checks; never repairs a schema."""
    _validate_target(config)
    runner = _migration_runner()
    migrations = runner.list_migrations(_resource("sql/migrations"))
    if not migrations:
        raise CLIError("core migrations missing; reinstall castellan-mem")
    with _connect(config) as conn:
        with conn.cursor() as cur:
            # Must be first SQL in the transaction. This is a server-enforced
            # read-only transaction, not merely a convention in this function.
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT to_regclass('public.migration_history')")
            if cur.fetchone()[0] is None:
                raise CLIError("schema is not initialized; run castellan-mem db upgrade with the same connection options")
            cur.execute("SELECT version, checksum FROM public.migration_history")
            applied = dict(cur.fetchall())
            missing = missing_required(applied)
            if missing:
                raise CLIError("missing required migrations: " + ", ".join(missing) +
                               "; run castellan-mem db upgrade with the same connection options")
            for version, _filename, _path, checksum, _text in migrations:
                if applied.get(version) and applied[version] != checksum:
                    raise CLIError(f"migration checksum mismatch: {version}; restore the matching core release")
            cur.execute("""
                SELECT count(*) FROM information_schema.columns
                 WHERE table_schema = 'public' AND table_name = 'conversations'
                   AND column_name IN ('embed_model', 'embed_dim')
            """)
            if int(cur.fetchone()[0]) != 2:
                raise CLIError("embed version columns missing; run castellan-mem db upgrade with the same connection options")


def _docker(args: list[str], *, environ: dict[str, str] | None = None) -> str:
    try:
        result = subprocess.run(["docker", *args], capture_output=True, text=True,
                                env=environ, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        raise CLIError("Docker unavailable or timed out; verify Docker is installed and running") from None
    if result.returncode:
        raise CLIError("Docker command failed; verify daemon access, resource names and image build prerequisites")
    return result.stdout


def _inspect(kind: str, name: str) -> dict | None:
    # Listing first distinguishes missing objects from daemon/auth failures;
    # name filters are substring matches, so require an exact match locally.
    args = [kind, "ls"]
    if kind == "container":
        args.append("--all")
    args.extend(["--filter", f"name={name}", "--format", "{{.Names}}" if kind == "container" else "{{.Name}}"])
    names = _docker(args).splitlines()
    if name not in names:
        return None
    values = json.loads(_docker([kind, "inspect", name]))
    if not isinstance(values, list) or len(values) != 1:
        raise CLIError("Docker inspection returned an unexpected object")
    return values[0]


def _managed_name(name: str) -> None:
    if not re.fullmatch(r"castellan-mem-[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
        raise CLIError("managed resource names must start with castellan-mem- and contain only Docker name characters")


def _require_owned_container(item: dict, config: CastellanConfig, volume: str) -> None:
    settings = item.get("Config") or {}
    labels = settings.get("Labels") or {}
    bindings = (item.get("HostConfig") or {}).get("PortBindings") or {}
    mounts = item.get("Mounts") or []
    env = set(settings.get("Env") or [])
    if not (
        labels.get(OWNER_LABEL) == OWNER_VALUE
        and settings.get("Image") == IMAGE
        and bindings == {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(config.port)}]}
        and len(mounts) == 1 and mounts[0].get("Type") == "volume"
        and mounts[0].get("Name") == volume
        and mounts[0].get("Destination") == "/var/lib/postgresql/data"
        and f"POSTGRES_USER={config.user}" in env
        and f"POSTGRES_DB={config.database}" in env
    ):
        raise CLIError("existing container is foreign or its configuration differs; refusing to adopt or modify it")


def _wait_ready(config: CastellanConfig) -> None:
    deadline = time.monotonic() + 90
    while True:
        try:
            with _connect(config):
                return
        except Exception:
            if time.monotonic() >= deadline:
                raise CLIError("core database did not become ready within 90 seconds; verify credentials and container health") from None
            time.sleep(1)


def _require_owned_volume(item: dict) -> None:
    if (item.get("Labels") or {}).get(OWNER_LABEL) != OWNER_VALUE:
        raise CLIError("existing volume is foreign; refusing to adopt or modify it")


def _require_exclusive_volume(volume: str, container: str) -> None:
    users = _docker(["container", "ls", "--all", "--filter", f"volume={volume}",
                     "--format", "{{.Names}}"]).splitlines()
    if any(name != container for name in users):
        raise CLIError("core volume is attached to another container; refusing shared database storage")


def setup_database(config: CastellanConfig, container: str, volume: str) -> None:
    """Build/start only labeled core resources. No removal, reset or adoption."""
    _validate_target(config)
    if config.host != "127.0.0.1":
        raise CLIError("managed setup requires --host 127.0.0.1")
    _managed_name(container)
    _managed_name(volume)
    item = _inspect("container", container)
    vol = _inspect("volume", volume)
    if item is not None:
        _require_owned_container(item, config, volume)
    if vol is not None:
        _require_owned_volume(vol)
        _require_exclusive_volume(volume, container)
    if item is not None and vol is None:
        raise CLIError("owned container volume is missing; refusing to modify it")
    if item is None:
        _docker(["build", "--tag", IMAGE, str(_resource("docker"))])
        if vol is None:
            _docker(["volume", "create", "--label", f"{OWNER_LABEL}={OWNER_VALUE}", volume])
            # Docker volume create can return an already-existing volume in a
            # race. Inspect the object it actually returned before mounting it.
            created = _inspect("volume", volume)
            if created is None:
                raise CLIError("core volume disappeared during setup")
            _require_owned_volume(created)
            _require_exclusive_volume(volume, container)
        environ = os.environ.copy()
        environ["POSTGRES_PASSWORD"] = config.password.reveal()
        _docker([
            "run", "--detach", "--name", container,
            "--label", f"{OWNER_LABEL}={OWNER_VALUE}",
            "--publish", f"127.0.0.1:{config.port}:5432",
            "--mount", f"type=volume,source={volume},target=/var/lib/postgresql/data",
            "--env", f"POSTGRES_USER={config.user}",
            "--env", f"POSTGRES_DB={config.database}",
            "--env", "POSTGRES_PASSWORD", IMAGE,
        ], environ=environ)
    elif not (item.get("State") or {}).get("Running"):
        # ID, not name: do not start a replaced container in a name race.
        _docker(["start", item["Id"]])
    _wait_ready(config)
    upgrade_database(config)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="castellan-mem", description=__doc__,
        epilog=f"Credentials: set {CREDENTIAL_ENV_VAR}; no password flags or host configuration files are read.")
    domains = parser.add_subparsers(dest="domain", required=True)
    db = domains.add_parser("db", help="explicit core database lifecycle")
    commands = db.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("setup", "build/start the core-owned Docker DB, then upgrade/check"),
        ("create", "create the database on an existing PostgreSQL server (no migrations)"),
        ("upgrade", "apply the bundled migrations, then check readiness"),
        ("check", "read-only migration/head/column verification"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument("--port", type=int, default=DEFAULT_PORT)
        command.add_argument("--user", default="castellan")
        command.add_argument("--database", default="castellan_mem")
        if name == "setup":
            command.add_argument("--container", default=CONTAINER)
            command.add_argument("--volume", default=VOLUME)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.port in PROTECTED_PORTS:
            raise CLIError("protected database port refused (5450, 5452, 5461)")
        config = CastellanConfig.from_environment(
            os.environ, host=args.host, port=args.port, user=args.user,
            database=args.database, application_name="castellan-mem-db")
        if args.command == "setup":
            setup_database(config, args.container, args.volume)
        else:
            {"create": create_database, "upgrade": upgrade_database,
             "check": check_database}[args.command](config)
        print(f"castellan-mem db {args.command}: complete")
        return 0
    except (CLIError, ConfigError) as exc:
        print(f"castellan-mem: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Driver/daemon messages may contain secrets or SQL. Never print them.
        print(f"castellan-mem: database operation failed ({type(exc).__name__}); verify connection settings and permissions", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
