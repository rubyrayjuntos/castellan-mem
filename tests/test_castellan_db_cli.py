"""CLI unit tests: Docker/DB doubles avoid touching any existing instance.

Real disposable-container acceptance is a separate stage-4 E2E gate.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from castellan_mem import db_cli as cli
from castellan_mem.config import CastellanConfig, SecretStr


@pytest.fixture
def config():
    return CastellanConfig(password=SecretStr("unit-secret"), port=5473,
                           user="castellan", database="castellan_mem")


@pytest.mark.parametrize("command", ["setup", "create", "upgrade", "check"])
@pytest.mark.parametrize("port", [5450, 5452, 5461])
def test_protected_ports_fail_before_io(monkeypatch, command, port, capsys):
    monkeypatch.setenv("CASTELLAN_PG_PASSWORD", "unit-secret")
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: pytest.fail("connected"))
    monkeypatch.setattr(cli, "_docker", lambda *a, **k: pytest.fail("docker"))
    assert cli.main(["db", command, "--port", str(port)]) == 2
    assert "unit-secret" not in capsys.readouterr().err


def test_missing_password_does_not_read_hermes_credentials(monkeypatch, capsys):
    monkeypatch.delenv("CASTELLAN_PG_PASSWORD", raising=False)
    monkeypatch.setenv("HERMES_PG_PASSWORD", "never-use-me")
    assert cli.main(["db", "upgrade"]) == 2
    assert "CASTELLAN_PG_PASSWORD" in capsys.readouterr().err


def test_help_is_credential_free(monkeypatch):
    monkeypatch.delenv("CASTELLAN_PG_PASSWORD", raising=False)
    with pytest.raises(SystemExit) as exc:
        cli.main(["db", "--help"])
    assert exc.value.code == 0


def owned_container(config):
    return {"Id": "owned-id", "Config": {
        "Labels": {cli.OWNER_LABEL: cli.OWNER_VALUE}, "Image": cli.IMAGE,
        "Env": [f"POSTGRES_USER={config.user}", f"POSTGRES_DB={config.database}"]},
        "HostConfig": {"PortBindings": {"5432/tcp": [
            {"HostIp": "127.0.0.1", "HostPort": str(config.port)}]}},
        "Mounts": [{"Type": "volume", "Name": cli.VOLUME,
                    "Destination": "/var/lib/postgresql/data"}],
        "State": {"Running": True}}


@pytest.mark.parametrize("mutation", ["label", "port", "host", "mount", "database", "image"])
def test_foreign_container_is_never_started_or_changed(config, monkeypatch, mutation):
    item = owned_container(config)
    if mutation == "label":
        item["Config"]["Labels"] = {}
    elif mutation == "port":
        item["HostConfig"]["PortBindings"]["5432/tcp"][0]["HostPort"] = "5452"
    elif mutation == "host":
        item["HostConfig"]["PortBindings"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
    elif mutation == "mount":
        item["Mounts"][0]["Name"] = "hermes-pgdata"
    elif mutation == "database":
        item["Config"]["Env"] = ["POSTGRES_DB=hermes_memory"]
    else:
        item["Config"]["Image"] = "foreign-image"
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: item)
    monkeypatch.setattr(cli, "_docker", lambda *a, **k: pytest.fail("mutating docker"))
    with pytest.raises(cli.CLIError):
        cli.setup_database(config, cli.CONTAINER, cli.VOLUME)


def test_foreign_volume_is_not_adopted(config, monkeypatch):
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        None if kind == "container" else {"Labels": {}}))
    monkeypatch.setattr(cli, "_docker", lambda *a, **k: pytest.fail("mutating docker"))
    with pytest.raises(cli.CLIError, match="volume"):
        cli.setup_database(config, cli.CONTAINER, cli.VOLUME)


def test_existing_owned_container_reused_without_build_or_create(config, monkeypatch):
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        owned_container(config) if kind == "container" else
        {"Labels": {cli.OWNER_LABEL: cli.OWNER_VALUE}}))
    def docker(args, **kw):
        if args[:2] == ["container", "ls"]:
            return cli.CONTAINER + "\n"
        pytest.fail("mutating docker")
    monkeypatch.setattr(cli, "_docker", docker)
    monkeypatch.setattr(cli, "_wait_ready", lambda c: None)
    monkeypatch.setattr(cli, "upgrade_database", lambda c: None)
    cli.setup_database(config, cli.CONTAINER, cli.VOLUME)


def test_setup_binds_only_loopback_and_password_is_not_an_argument(config, monkeypatch):
    calls = []
    volumes = iter([None, {"Labels": {cli.OWNER_LABEL: cli.OWNER_VALUE}}])
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        None if kind == "container" else next(volumes)))
    monkeypatch.setattr(cli, "_docker", lambda args, **kw: calls.append((args, kw)) or "")
    monkeypatch.setattr(cli, "_wait_ready", lambda c: None)
    monkeypatch.setattr(cli, "upgrade_database", lambda c: None)
    cli.setup_database(config, cli.CONTAINER, cli.VOLUME)
    args, kw = next(c for c in calls if c[0][0] == "run")
    assert "127.0.0.1:5473:5432" in args
    assert "unit-secret" not in str(args)
    assert kw["environ"]["POSTGRES_PASSWORD"] == "unit-secret"
    assert "--env" in args and "POSTGRES_PASSWORD" in args
    assert f"source={cli.VOLUME}" in args[args.index("--mount") + 1]
    assert args[args.index("--name") + 1] == cli.CONTAINER
    assert args[-1] == cli.IMAGE


def test_owned_volume_attached_to_foreign_container_is_refused(config, monkeypatch):
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        None if kind == "container" else {"Labels": {cli.OWNER_LABEL: cli.OWNER_VALUE}}))
    def docker(args, **kw):
        if args[:2] == ["container", "ls"]:
            return "foreign-database\n"
        pytest.fail("must not mutate a shared volume")
    monkeypatch.setattr(cli, "_docker", docker)
    with pytest.raises(cli.CLIError, match="another container"):
        cli.setup_database(config, cli.CONTAINER, cli.VOLUME)


def test_volume_create_race_does_not_adopt_foreign_volume(config, monkeypatch):
    volumes = iter([None, {"Labels": {}}])
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        None if kind == "container" else next(volumes)))
    calls = []
    monkeypatch.setattr(cli, "_docker", lambda args, **kw: calls.append(args) or "")
    with pytest.raises(cli.CLIError, match="foreign"):
        cli.setup_database(config, cli.CONTAINER, cli.VOLUME)
    assert not any(args[0] in {"run", "start"} for args in calls)


def test_stopped_owned_container_starts_by_id(config, monkeypatch):
    item = owned_container(config)
    item["State"]["Running"] = False
    monkeypatch.setattr(cli, "_inspect", lambda kind, name: (
        item if kind == "container" else {"Labels": {cli.OWNER_LABEL: cli.OWNER_VALUE}}))
    calls = []
    monkeypatch.setattr(cli, "_docker", lambda args, **kw: calls.append(args) or "")
    monkeypatch.setattr(cli, "_wait_ready", lambda c: None)
    monkeypatch.setattr(cli, "upgrade_database", lambda c: None)
    cli.setup_database(config, cli.CONTAINER, cli.VOLUME)
    assert ["start", "owned-id"] in calls
    assert not any(args[0] in {"build", "run"} for args in calls)


def test_setup_refuses_remote_host_before_docker(config, monkeypatch):
    monkeypatch.setattr(cli, "_docker", lambda *a, **k: pytest.fail("docker"))
    with pytest.raises(cli.CLIError):
        cli.setup_database(replace(config, host="example.com"), cli.CONTAINER, cli.VOLUME)


@given(st.text().filter(lambda n: not n.startswith("castellan-mem-")))
def test_managed_names_cannot_adopt_foreign_namespace(name):
    with pytest.raises(cli.CLIError):
        cli._managed_name(name)


def test_upgrade_reuses_runner_with_explicit_dsn_and_resources(config, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_require_extensions", lambda c: None)
    runner = SimpleNamespace(main=lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(cli, "_migration_runner", lambda: runner)
    monkeypatch.setattr(cli, "check_database", lambda c: calls.append(c))
    cli.upgrade_database(config)
    assert calls[0][0] == "--dsn"
    assert "5473" in calls[0][1]
    assert "--migrations-dir" in calls[0]
    assert calls[-1] == config


def test_migration_failure_does_not_leak_runner_output(config, monkeypatch, capsys):
    def fail(argv):
        print("unit-secret postgres://private")
        return 1
    monkeypatch.setattr(cli, "_require_extensions", lambda c: None)
    monkeypatch.setattr(cli, "_migration_runner", lambda: SimpleNamespace(main=fail))
    with pytest.raises(cli.CLIError, match="migration"):
        cli.upgrade_database(config)
    out = capsys.readouterr()
    assert "unit-secret" not in out.out + out.err


def test_resources_are_complete_and_reuse_canonical_files():
    root = Path(__file__).resolve().parents[1]
    assert cli._resource("scripts/migrate.py").read_bytes() == (root / "scripts/migrate.py").read_bytes()
    assert cli._resource("docker/Dockerfile").is_file()
    assert cli._resource("sql/migrations/V1__vector_age.sql").is_file()


def test_docker_failures_are_sanitized(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="unit-secret", stderr="unit-secret"))
    with pytest.raises(cli.CLIError) as exc:
        cli._docker(["version"])
    assert "unit-secret" not in str(exc.value)


def test_inspect_distinguishes_absent_from_daemon_failure(monkeypatch):
    monkeypatch.setattr(cli, "_docker", lambda args, **kw: "")
    assert cli._inspect("container", cli.CONTAINER) is None
    monkeypatch.setattr(cli, "_docker", lambda args, **kw: (_ for _ in ()).throw(cli.CLIError("daemon")))
    with pytest.raises(cli.CLIError, match="daemon"):
        cli._inspect("container", cli.CONTAINER)


def test_inspect_returns_only_exact_name(monkeypatch):
    def docker(args, **kw):
        if args[1] == "ls":
            return cli.CONTAINER + "-foreign\n"
        pytest.fail("must not inspect prefix match")
    monkeypatch.setattr(cli, "_docker", docker)
    assert cli._inspect("container", cli.CONTAINER) is None


class RecordingConnection:
    """Minimal DB-API double: captures SQL, never opens a real socket."""

    def __init__(self, rows):
        self.rows = iter(rows)
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def cursor(self):
        return self

    def execute(self, query, params=None):
        self.queries.append((query, params))

    def fetchone(self):
        return next(self.rows)

    def fetchall(self):
        return next(self.rows)


@pytest.mark.parametrize("available,missing", [([], "age, vector"), ([("age",)], "vector"), ([("vector",)], "age")])
def test_missing_extensions_named_before_migration(config, monkeypatch, available, missing):
    db = RecordingConnection([available])
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: db)
    monkeypatch.setattr(cli, "_migration_runner", lambda: pytest.fail("migration attempted"))
    with pytest.raises(cli.CLIError, match="missing PostgreSQL extensions: " + missing):
        cli.upgrade_database(config)
    assert db.queries[0][0] == "SET TRANSACTION READ ONLY"
    assert all(str(q).startswith(("SELECT", "SET TRANSACTION")) for q, _ in db.queries)


def test_check_is_server_enforced_read_only(config, monkeypatch):
    runner = cli._migration_runner()
    migrations = runner.list_migrations(cli._resource("sql/migrations"))
    db = RecordingConnection([
        ("migration_history",), [(m[0], m[3]) for m in migrations], (2,)])
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: db)
    cli.check_database(config)
    assert db.queries[0][0] == "SET TRANSACTION READ ONLY"
    assert all(str(q).lstrip().startswith(("SELECT", "SET TRANSACTION READ ONLY"))
               for q, _params in db.queries)


@pytest.mark.parametrize("rows,match", [
    ([(None,)], "castellan-mem db upgrade"),
    ([("migration_history",), []], "missing required migrations"),
])
def test_check_does_not_repair_missing_schema(config, monkeypatch, rows, match):
    db = RecordingConnection(rows)
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: db)
    with pytest.raises(cli.CLIError, match=match):
        cli.check_database(config)
    assert all(str(q).lstrip().startswith(("SELECT", "SET TRANSACTION READ ONLY"))
               for q, _params in db.queries)


def test_check_refuses_checksum_drift(config, monkeypatch):
    runner = cli._migration_runner()
    migrations = runner.list_migrations(cli._resource("sql/migrations"))
    applied = [(m[0], m[3]) for m in migrations]
    applied[0] = (applied[0][0], "wrong")
    db = RecordingConnection([("migration_history",), applied])
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: db)
    with pytest.raises(cli.CLIError, match="checksum mismatch"):
        cli.check_database(config)


def test_create_quotes_identifiers_and_never_applies_migrations(config, monkeypatch):
    db = RecordingConnection([None])
    connects = []
    def connect(c, **kwargs):
        connects.append((c, kwargs))
        return db
    monkeypatch.setattr(cli, "_connect", connect)
    monkeypatch.setattr(cli, "upgrade_database", lambda c: pytest.fail("migration"))
    unusual = replace(config, database='db"; DROP DATABASE other; --')
    cli.create_database(unusual)
    assert connects[0][0].database == "postgres"
    assert connects[0][1] == {"autocommit": True}
    query = db.queries[-1][0].as_string()
    assert query == 'CREATE DATABASE "db""; DROP DATABASE other; --" OWNER "castellan"'


def test_create_existing_database_is_non_destructive(config, monkeypatch):
    db = RecordingConnection([(1,)])
    monkeypatch.setattr(cli, "_connect", lambda *a, **k: db)
    cli.create_database(config)
    assert len(db.queries) == 1
    assert db.queries[0][0].startswith("SELECT")


def test_raw_driver_exception_is_not_printed(monkeypatch, capsys):
    monkeypatch.setenv("CASTELLAN_PG_PASSWORD", "unit-secret")
    def fail(c):
        raise RuntimeError("unit-secret private SQL contents")
    monkeypatch.setattr(cli, "check_database", fail)
    assert cli.main(["db", "check"]) == 1
    out = capsys.readouterr()
    assert "unit-secret" not in out.out + out.err
    assert "private SQL" not in out.out + out.err
