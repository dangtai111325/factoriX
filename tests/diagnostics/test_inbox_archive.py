"""File and policy checks using synthetic data only, without an external database."""
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tools.diagnostics import inbox_archive as archive


def fixture():
    raw = '{"reading":9007199254740993,"time":"2026-01-01T12:00:00Z"}'
    ledger = json.dumps({"source_kind": "signal", "stream_kind": "signal_operational",
                         "content_hash": archive.canonical(raw)})
    return {"format": 1, "rows": [{"ledger": ledger, "payload": raw}]}


@pytest.mark.skipif(os.name != "posix", reason="POSIX maintenance host only")
def test_archive_is_private_exclusive_and_reverified(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    path = root / "page.gz"
    doc = fixture()
    checksum = archive.store(path, doc)["sha256"]
    assert archive.read_file(path, checksum) == doc
    assert not path.stat().st_mode & 0o077
    with pytest.raises(FileExistsError):
        archive.store(path, doc)
    with pytest.raises(archive.Refused, match="digest"):
        archive.read_file(path, "0" * 64)
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(archive.Refused, match="digest"):
        archive.read_file(path, checksum)
    root.chmod(0o750)
    with pytest.raises(archive.Refused, match="private"):
        archive.read_file(path, checksum)


@pytest.mark.asyncio
async def test_archive_honors_combined_horizon_and_skips_unverifiable_numbers():
    scope = dict(tenant=str(uuid4()), peer=str(uuid4()), generation=str(uuid4()),
                 stream="signal_recorded", limit=2, after=0,
                 retention_days=30, offline_days=20, restore_days=25)
    first = fixture()["rows"][0]
    normalized = dict(ledger=json.dumps({"content_hash": archive.canonical('{"n": 1e20}')}),
                      payload='{"n": 100000000000000000000}')
    db = SimpleNamespace(fetchval=AsyncMock(return_value=False),
                         fetch=AsyncMock(return_value=[dict(first, seq=2, stored=80),
                                                       dict(normalized, seq=3, stored=64)]))
    rows, report = await archive.scan(db, scope)
    assert rows == [first]
    assert db.fetch.await_args.args[-1] == report["horizon_days"] == 45
    assert report["next_after"] == 3 and report["unverified_hash"] == 1
    for key, value in (("restore_days", 0), ("limit", 251), ("stream", "model_recorded")):
        with pytest.raises(archive.Refused):
            await archive.scan(db, {**scope, key: value})
    db.fetchval.return_value = True
    with pytest.raises(archive.Refused, match="pending"):
        await archive.scan(db, scope)
    db.fetch.assert_awaited_once()
