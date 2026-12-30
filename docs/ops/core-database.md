# Core-owned database

The standalone `castellan-mem` distribution provides `castellan-mem db` without
Hermes or its installer. This implements stage 4 of issue #382 under the
[contract clarification](https://github.com/rubyrayjuntos/castellan-mem/issues/382#issuecomment-8204797340).
The [package contract](../specs/fragments/CASTELLAN-PACKAGE.md) traces this work
to V1, K1 application independence, and the Core and local service objective.

## Managed setup

Install the core wheel, provide `CASTELLAN_PG_PASSWORD` through your local secret
manager/environment, and run:

```sh
castellan-mem db setup
castellan-mem db check
```

Do not put passwords in command arguments, source files or shell history.
The command never reads Hermes credentials, `.env`, profiles or plugin config.
Docker must be installed and accessible. Setup builds the packaged Dockerfile
(Apache AGE PostgreSQL 17 plus pgvector), creates owned storage, starts the
container, waits for PostgreSQL, and applies/checks the packaged migrations.

Defaults are independent of the Hermes installation:

| Resource | Default |
| --- | --- |
| Container | `castellan-mem-postgres` |
| Volume | `castellan-mem-pgdata` |
| Image | `castellan-mem-postgres:local` |
| Address | `127.0.0.1:5473` |
| User | `castellan` |
| Database | `castellan_mem` |

Setup accepts `--container`, `--volume`, `--port`, `--user`, and `--database`.
Managed resource names must begin with `castellan-mem-`; setup only binds to
loopback. Existing resources must carry the core ownership label and match the
requested configuration. Foreign containers/volumes and shared storage are
refused, not adopted or removed. Setup starts a matching stopped container;
it does not recreate one. An unsuccessful setup can leave its owned resources
for inspection and retry. There is no automatic reset or destructive cleanup.

Ports 5450, 5452 and 5461 are protected: every new database command refuses them
before connecting or invoking Docker. The commands do not change the legacy
adapter's behavior or database. Back up your database before upgrades.

## Existing PostgreSQL server

Use explicit options for a server you administer:

```sh
castellan-mem db create --host 127.0.0.1 --port 5473 --user castellan --database castellan_mem
castellan-mem db upgrade --host 127.0.0.1 --port 5473 --user castellan --database castellan_mem
castellan-mem db check --host 127.0.0.1 --port 5473 --user castellan --database castellan_mem
```

`create` only creates a missing database, using the existing user as owner;
it requires access to the `postgres` maintenance database and CREATEDB.
It never drops a database or applies migrations. `upgrade` explicitly applies
pending packaged migrations through the existing canonical migrator, preserving
its advisory lock, numeric ordering and checksums. The server must provide
Apache AGE (`age`) and pgvector (`vector`); unavailable extensions are named in
the error before migration writes. Repeating create/upgrade against a current
database preserves its schema, migration history and data.

`check` uses a server-enforced read-only transaction to verify required migration
versions, recorded checksums and embedding-version columns. It does not repair
anything. Exit code 0 means complete; nonzero means refused or failed, with a
sanitized diagnostic. No command prints a password or raw driver exception.

## Opening the core

Importing the core, constructing configuration/store handles, and constructing
an unentered `open_castellan` context perform no connection, DDL or container
action. Entering an authorized `open_castellan` context retains the existing
schema-verification connection. It never provisions or migrates. Missing
migrations raise `SchemaNotReady` with instructions to run
`castellan-mem db upgrade` with the same connection options.

There is no setup marker and no requirement to run setup first. An independently
pre-migrated database opens normally. Database credentials and explicit core
configuration remain separate from the caller's authority grants.

## Disposable verification

`tests/test_castellan_stage4_inert.py` exercises the import/construction boundary
in a fresh interpreter and checks SQL-only authorized opening with a recording
pool. Doubles are used there to catch attempted I/O and DDL deterministically;
the real database proof is `scripts/prove_castellan_stage4.py`.

Run that script with an isolated interpreter containing the installed core wheel,
from outside the checkout. It creates uniquely named disposable containers and
volumes, verifies opening without mutation, saves a record, repeats create and
upgrade, compares schema/data/history hashes, tests refusal with a missing
migration, and destroys its disposable resources in `finally`. It intentionally
uses no embedding model; it is database-lifecycle evidence, not embedding-quality
evidence. It refuses the protected ports. See `--help` for its port option.
