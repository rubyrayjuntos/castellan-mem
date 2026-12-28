"""Read-back proof across the v1.9.0 and castellan_mem namespaces."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest

from castellan_mem import AuthorityPolicy, CastellanConfig, get, open_castellan

pytestmark = pytest.mark.integration

V19_TAG = "v1.9.0"


def _extract_v19_package(tmp_path: Path) -> Path:
    archive = tmp_path / "v1.9.0.tar"
    with archive.open("wb") as stream:
        subprocess.run(
            ["git", "archive", "--format=tar", V19_TAG, "src/castellan"],
            check=True,
            stdout=stream,
        )
    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path, filter="data")
    return tmp_path / "src"


def _v19_write(package_root: Path, dsn: str, owner: str, key: str, text: str) -> dict:
    parts = urlsplit(dsn)
    script = r'''
import asyncio, json, os
from castellan import AuthorityPolicy, CastellanConfig, open_castellan, remember

async def main():
    owner = os.environ["CASTELLAN_OWNER"]
    key = os.environ["CASTELLAN_KEY"]
    text = os.environ["CASTELLAN_TEXT"]
    policy = AuthorityPolicy()
    caller = policy.issue_subject("v1.9-writer")
    policy.grant(caller, owner=owner, scope="notes", actions={"open", "remember"})
    cfg = CastellanConfig.from_environment(
        {"CASTELLAN_PG_PASSWORD": os.environ["CASTELLAN_PASSWORD"]},
        host=os.environ["CASTELLAN_HOST"], port=int(os.environ["CASTELLAN_PORT"]),
        user=os.environ["CASTELLAN_USER"], database=os.environ["CASTELLAN_DATABASE"],
        application_name="castellan-v19-compat",
    )
    async with open_castellan(
        config=cfg, policy=policy, caller=caller, version="0.1",
        principal="v1.9.0", owner=owner, scope="notes",
    ) as handle:
        result = await remember(
            handle, caller, key=key, source="v1.9.0", origin="compatibility-test",
            text=text, at="2026-01-01T00:00:00+00:00",
        )
        print(json.dumps(result.to_dict()))

asyncio.run(main())
'''
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(package_root),
        "CASTELLAN_OWNER": owner,
        "CASTELLAN_KEY": key,
        "CASTELLAN_TEXT": text,
        "CASTELLAN_PASSWORD": unquote(parts.password or ""),
        "CASTELLAN_HOST": parts.hostname or "127.0.0.1",
        "CASTELLAN_PORT": str(parts.port or 5432),
        "CASTELLAN_USER": unquote(parts.username or "hermes"),
        "CASTELLAN_DATABASE": (parts.path or "/hermes_test").lstrip("/"),
    })
    completed = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True,
        check=True,
    )
    return json.loads(completed.stdout)


async def test_v19_write_is_readable_through_new_namespace(
    hermes_test_dsn, migrated_db, tmp_path,
):
    """Write using the tagged v1.9.0 package, then read using castellan_mem."""
    del migrated_db
    parts = urlsplit(hermes_test_dsn)
    assert parts.hostname in {"127.0.0.1", "localhost", "::1"}
    assert (parts.port or 5432) not in {5450, 5452}
    assert (parts.path or "").lstrip("/") == "hermes_test"

    owner = f"v19-namespace-{uuid4().hex}"
    key = f"compat-{uuid4().hex}"
    text = "Written by the v1.9.0 package and read by castellan_mem."
    result = _v19_write(_extract_v19_package(tmp_path), hermes_test_dsn, owner, key, text)
    assert result["status"] == "durable"

    password = unquote(parts.password or "")
    config = CastellanConfig.from_environment(
        {"CASTELLAN_PG_PASSWORD": password},
        host=parts.hostname or "127.0.0.1", port=parts.port or 5432,
        user=unquote(parts.username or "hermes"), database="hermes_test",
        application_name="castellan-mem-v19-readback",
    )
    policy = AuthorityPolicy()
    caller = policy.issue_subject("castellan-mem-reader")
    policy.grant(caller, owner=owner, scope="notes", actions={"open", "get"})
    async with open_castellan(
        config=config, policy=policy, caller=caller, version="0.1",
        principal="castellan_mem", owner=owner, scope="notes",
    ) as handle:
        read = await get(handle, caller, ref=result["ref"])

    assert read.status == "ok"
    assert read.item is not None
    assert read.item.text == text
    assert read.item.source == "v1.9.0"
