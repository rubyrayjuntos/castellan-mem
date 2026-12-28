"""Real-database proof for the public per-session end boundary (#387)."""
from __future__ import annotations

import asyncio
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import asyncpg
import pytest

from castellan_mem import AuthorityPolicy, CastellanConfig, end_session, open_castellan, record_turn
from castellan_mem.embedding import warm_local_embedder
from hermes_librarian.config import HermesLibrarianConfig
from hermes_librarian.provider import HermesLibrarianMemoryProvider

pytestmark = pytest.mark.integration

ACTIONS = ("open", "record_turn", "end_session")


@pytest.fixture
def guarded_config(request, hermes_test_dsn, tmp_path, monkeypatch):
    """Disposable integration target; reject production ports and databases."""
    import psycopg

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    parts = urlsplit(hermes_test_dsn)
    port = parts.port or 5432
    if (
        parts.scheme not in ("postgres", "postgresql")
        or parts.hostname not in ("127.0.0.1", "localhost", "::1")
        or port in (5450, 5452)
        or parts.path != "/hermes_test"
        or not parts.username
        or not parts.password
        or parts.query
        or parts.fragment
    ):
        pytest.fail("refusing non-disposable database target", pytrace=False)
    try:
        with psycopg.connect(
            host=parts.hostname,
            port=port,
            dbname="postgres",
            user=unquote(parts.username),
            password=unquote(parts.password),
            connect_timeout=5,
        ) as conn:
            names = conn.execute("SELECT datname FROM pg_database").fetchall()
    except psycopg.OperationalError as exc:
        pytest.skip(f"disposable Postgres unavailable: {exc}")
    assert not any(name.startswith("hermes_memory") for (name,) in names)
    request.getfixturevalue("migrated_db")
    config = CastellanConfig.from_environment(
        {"CASTELLAN_PG_PASSWORD": unquote(parts.password)},
        host=parts.hostname,
        port=port,
        user=unquote(parts.username),
        database="hermes_test",
        application_name=f"castellan-session-end-{uuid4().hex[:8]}",
        embed_cache_dir=str(tmp_path / "models"),
        open_timeout_s=15,
        close_timeout_s=10,
    )
    warm_local_embedder(cache_dir=str(tmp_path / "models"))
    return config


async def _run_two_sessions(config, owner: str) -> list[dict]:
    policy = AuthorityPolicy()
    caller = policy.issue_subject(f"session-end-{owner}")
    policy.grant(caller, owner=owner, scope="notes", actions=ACTIONS)
    sessions = [f"session-{uuid4().hex[:8]}", f"session-{uuid4().hex[:8]}"]
    async with open_castellan(
        config=config,
        policy=policy,
        caller=caller,
        version="0.1",
        principal="integration",
        owner=owner,
        scope="notes",
    ) as handle:
        for session_id in sessions:
            turn = await record_turn(
                handle,
                caller,
                session_id=session_id,
                user_content=(
                    f"The durable session marker for {owner} is {session_id}; "
                    "retain this conversation boundary."
                ),
                assistant_content=(
                    f"Recorded the durable session marker for {owner} in {session_id}."
                ),
            )
            assert turn.status == "admitted"
            ended = await end_session(
                handle, caller, session_id=session_id, timeout_ms=10_000
            )
            assert ended.status == "complete", ended
            assert ended.session_id == session_id
            assert handle.is_open
    return [{"owner": owner, "session_id": session_id} for session_id in sessions]


@pytest.mark.asyncio
async def test_two_owners_two_conversations_end_without_cross_owner_leakage(
    guarded_config, hermes_test_dsn
) -> None:
    owners = [f"session-end-a-{uuid4().hex[:8]}", f"session-end-b-{uuid4().hex[:8]}"]
    expected = []
    for owner in owners:
        expected.extend(await _run_two_sessions(guarded_config, owner))

    parts = urlsplit(hermes_test_dsn)
    conn = await asyncpg.connect(hermes_test_dsn)
    try:
        conversation_rows = await conn.fetch(
            """
            SELECT agent_identity AS owner, session_id, count(*)::int AS n
            FROM conversations
            WHERE agent_identity = ANY($1::text[])
            GROUP BY agent_identity, session_id
            ORDER BY agent_identity, session_id
            """,
            owners,
        )
        job_rows = await conn.fetch(
            """
            SELECT owner, session_id, count(*)::int AS n
            FROM durable_job
            WHERE owner = ANY($1::text[])
            GROUP BY owner, session_id
            ORDER BY owner, session_id
            """,
            owners,
        )
    finally:
        await conn.close()

    expected_keys = {(row["owner"], row["session_id"]) for row in expected}
    actual_conversation_keys = {(row["owner"], row["session_id"]) for row in conversation_rows}
    actual_job_keys = {(row["owner"], row["session_id"]) for row in job_rows}
    assert actual_conversation_keys == expected_keys
    assert actual_job_keys == expected_keys
    assert all(row["n"] == 2 for row in conversation_rows)
    assert all(row["n"] == 2 for row in job_rows)
    assert parts.path.endswith("hermes_test")


@pytest.mark.asyncio
async def test_end_session_repeat_is_idempotent_against_real_database(
    guarded_config, hermes_test_dsn
) -> None:
    owner = f"session-end-repeat-{uuid4().hex[:8]}"
    policy = AuthorityPolicy()
    caller = policy.issue_subject("session-end-repeat")
    policy.grant(caller, owner=owner, scope="notes", actions=ACTIONS)
    session_id = f"repeat-{uuid4().hex[:8]}"

    async with open_castellan(
        config=guarded_config,
        policy=policy,
        caller=caller,
        version="0.1",
        principal="integration",
        owner=owner,
        scope="notes",
    ) as handle:
        turn = await record_turn(
            handle,
            caller,
            session_id=session_id,
            user_content="The repeat boundary must not duplicate durable work.",
            assistant_content=(
                "The repeat boundary is safe to retry without duplicating durable work."
            ),
        )
        assert turn.status == "admitted"
        assert turn.filtered_roles == ()
        assert len(turn.op_ids) == 2
        first = await end_session(handle, caller, session_id=session_id, timeout_ms=10_000)
        second = await end_session(handle, caller, session_id=session_id, timeout_ms=10_000)
        assert first == second
        assert handle.is_open

    conn = await asyncpg.connect(hermes_test_dsn)
    try:
        row = await conn.fetchrow(
            "SELECT count(*)::int AS n FROM conversations "
            "WHERE agent_identity = $1 AND session_id = $2",
            owner,
            session_id,
        )
    finally:
        await conn.close()
    assert row["n"] == 2


@pytest.mark.asyncio
async def test_core_end_session_matches_current_plugin_path(
    guarded_config, hermes_test_dsn
) -> None:
    """The same turn pair leaves the same rows/jobs through both paths."""
    core_owner = f"parity-core-{uuid4().hex[:8]}"
    plugin_owner = f"parity-plugin-{uuid4().hex[:8]}"
    session_id = f"parity-{uuid4().hex[:8]}"
    user_text = "Parity marker: preserve this conversation boundary exactly."
    assistant_text = "Parity marker recorded; the session remains isolated."

    policy = AuthorityPolicy()
    caller = policy.issue_subject("parity-core")
    policy.grant(caller, owner=core_owner, scope="notes", actions=ACTIONS)
    async with open_castellan(
        config=guarded_config,
        policy=policy,
        caller=caller,
        version="0.1",
        principal="integration",
        owner=core_owner,
        scope="notes",
    ) as handle:
        turn = await record_turn(
            handle,
            caller,
            session_id=session_id,
            user_content=user_text,
            assistant_content=assistant_text,
        )
        assert turn.status == "admitted"
        ended = await end_session(handle, caller, session_id=session_id, timeout_ms=10_000)
        assert ended.status == "complete"

    plugin_config = HermesLibrarianConfig(
        dsn=hermes_test_dsn,
        embed_url="",
        memory_scope="shared",
        extract_mode="rules_only",
    )
    plugin = HermesLibrarianMemoryProvider(plugin_config)
    try:
        plugin.initialize(
            session_id=session_id,
            agent_identity=plugin_owner,
            principal="integration",
        )
        plugin.sync_turn(user_text, assistant_text, session_id=session_id)
        await asyncio.to_thread(plugin.on_session_end, None)
    finally:
        plugin.shutdown()

    conn = await asyncpg.connect(hermes_test_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT agent_identity AS owner, count(*)::int AS conversations
            FROM conversations
            WHERE agent_identity = ANY($1::text[])
            GROUP BY agent_identity
            ORDER BY agent_identity
            """,
            [core_owner, plugin_owner],
        )
        jobs = await conn.fetch(
            """
            SELECT owner, count(*)::int AS jobs
            FROM durable_job
            WHERE owner = ANY($1::text[])
            GROUP BY owner
            ORDER BY owner
            """,
            [core_owner, plugin_owner],
        )
    finally:
        await conn.close()

    assert [(row["owner"], row["conversations"]) for row in rows] == [
        (core_owner, 2),
        (plugin_owner, 2),
    ]
    assert [(row["owner"], row["jobs"]) for row in jobs] == [
        (core_owner, 2),
        (plugin_owner, 2),
    ]

