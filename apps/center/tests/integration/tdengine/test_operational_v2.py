"""S01. Native typed operational rows via taosws and both real reader adapters."""
from datetime import datetime, timedelta, timezone
import os
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.data_api import history as api
from factorix.application.integration_access import Principal
from factorix.modules import historian_service as historian
from factorix.modules import historian_sources as sources
from factorix.modules.history_repository import TDengineHistoryRepository
from factorix.platform.operational_v2 import OfflineOperationalV2, PilotError
from factorix.platform.tdengine import TDEngineClient, tenant_database_name


def _rows(signal, at, count):
    asset, connection = uuid4(), uuid4()
    return [dict(
        value_type="int64", value=2**53 + n, signal_id=signal, resource_id=asset, connection_id=connection,
        event_time=at + timedelta(microseconds=int(n > count)), acquired_at=at, source_time=at,
        event_uid="X" * 64 + f"-{n:03d}", source_seq=n, data_epoch=2,
        raw_quality="GOOD" if n % 2 else "UNCERTAIN",
    ) for n in range(1, count + 2)]


async def _public_pages(pilot, signal, start, end, limit, monkeypatch):
    tenant = pilot.tenant_id
    principal = Principal(uuid4(), uuid4(), tenant, uuid4(), 1)
    access = SimpleNamespace(revalidate=AsyncMock())
    service = api.HistoryReader(object(), access, snapshot="synthetic-catalog")
    provider = TDengineHistoryRepository(pilot)
    monkeypatch.setattr(api, "get_history_provider", lambda: provider)
    # No production credentials or PG catalog. Keep the identity and epoch constant.
    row = dict(id=signal, origin_id=principal.installation_id, otid=tenant, original_id=signal, replica=False,
               epoch=2, version=1, data_type="int64", unit=None, expected_interval_ms=1000)
    service._sources = AsyncMock(return_value={(str(signal), "operational"): (row, None)})
    cursor = None
    rows = []
    for _ in range(150):
        query = api.HistoryRequest.model_validate({
            "from": start, "to": end, "limit": limit,
            "series": [{"point_id": str(signal), "mode": "operational", "cursor": cursor}],
        })
        result = (await service.query(principal, query)).series[0]
        rows.extend((p.timestamp, p.id, p.value, p.quality.value) for p in result.points)
        cursor = result.next_cursor
        if cursor is None:
            return rows
    raise AssertionError("Data API cursor did not terminate")


async def _historian_pages(pilot, signal, start, end, limit):
    src = sources.SeriesSource("signal", str(signal), signal_id=signal, value_type="int64")
    ctx = historian._SeriesContext(sources.TableSeriesReader(pilot), pilot.tenant_id, pilot.db,
                                   2, "operational", "raw", limit, None, None, exporting=True)
    rows = []
    for _ in range(150):
        result = await historian._series_info(ctx, src, start, end)
        assert result.get("status", "OK") == "OK"
        rows.extend((datetime.fromisoformat(p["ts"]), p["event_uid"], p["value"], p["quality"])
                    for p in result["points"])
        ctx.cursor = result.get("next_cursor")
        if ctx.cursor is None:
            return rows
    raise AssertionError("Historian cursor did not terminate")


@pytest.mark.asyncio
async def test_same_microsecond_order_replay_and_two_readers(monkeypatch):
    tenant = uuid4()
    boundary = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=2)
    at = boundary - timedelta(microseconds=1)
    start, end = boundary - timedelta(seconds=1), boundary + timedelta(seconds=1)
    async with TDEngineClient(os.environ["FACTORIX_TDENGINE_DSN"]) as client:
        db = tenant_database_name(tenant)
        await client.ensure_tenant_database(tenant)
        try:
            pilot = OfflineOperationalV2(client, tenant)
            for count in (2, 100):
                for case in ("whole", "reverse", "split", "lost_ack"):
                    signal = uuid4()
                    rows = _rows(signal, at, count)
                    batch = rows.copy()
                    if case == "reverse":
                        batch.reverse()
                    if case == "split":
                        Random(20261228).shuffle(batch)
                    chunk = (1 if count == 2 else 13) if case == "split" else len(batch)
                    if case == "lost_ack":
                        # The real server commits the SQL before the transport loses its response.
                        send = client.write_batch

                        async def lose_receipt(*args):
                            result = await send(*args)
                            assert not result.failures
                            raise TimeoutError("synthetic lost receipt")

                        with monkeypatch.context() as dropped:
                            dropped.setattr(client, "write_batch", lose_receipt)
                            with pytest.raises(TimeoutError):
                                await pilot.write(signal, "int64", batch)
                        await pilot.write(signal, "int64", [rows[1]])
                        await pilot.write(signal, "int64", batch[::-1])
                    else:
                        for index in range(0, len(batch), chunk):
                            await pilot.write(signal, "int64", batch[index:index + chunk])
                    expected = [(r["event_time"], r["event_uid"], r["value"], r["raw_quality"]) for r in rows]
                    size = 1 if count == 2 else 7
                    assert await _public_pages(pilot, signal, start, end, size, monkeypatch) == expected
                    assert await _historian_pages(pilot, signal, start, end, size) == expected
                    assert await _public_pages(pilot, signal, start, end, 200, monkeypatch) == expected
                    assert await _historian_pages(pilot, signal, start, end, 200) == expected
                    src = sources.SeriesSource("signal", str(signal), signal_id=signal, value_type="int64")
                    ctx = historian._SeriesContext(sources.TableSeriesReader(pilot), tenant, db, 2,
                                                   "operational", "bucket", 10, None, 60000)
                    buckets = await historian._series_info(ctx, src, start, end)
                    assert [p["count"] for p in buckets["points"]] == [count, 1]
                    with pytest.raises(PilotError, match="UID_CONFLICT"):
                        await pilot.write(signal, "int64", [dict(rows[1], value=0)])
                    assert len((await pilot.read(signal, "int64")).rows) == count + 1
                    print(f"v2 {case} · {count + 1} exact rows · two readers · paged and full")
            # Maximum width canonical UID including four-byte codepoints, reused in a different epoch.
            signal = uuid4()
            a, b = _rows(signal, at, 1)
            a["event_uid"] = "𝄞" * 256
            b["event_uid"] = "𝄞" * 255 + "中"
            await pilot.write(signal, "int64", [a, b, dict(a, data_epoch=1, value=0), dict(b, data_epoch=3, value=0)])
            assert len((await pilot.read(signal, "int64")).rows) == 4
            public = await _public_pages(pilot, signal, start, end, 1, monkeypatch)
            assert [r[1] for r in public] == [a["event_uid"], b["event_uid"]]
            assert await _historian_pages(pilot, signal, start, end, 1) == public
        finally:
            await client.drop_database(db, confirm=True)


@pytest.mark.asyncio
async def test_offline_copy_exact_retry_and_legacy_rollback():
    tenant, signal = uuid4(), uuid4()
    at = datetime.now(timezone.utc).replace(microsecond=123456) - timedelta(minutes=3)
    async with TDEngineClient(os.environ["FACTORIX_TDENGINE_DSN"]) as client:
        db = await client.ensure_operational_schema(tenant)
        try:
            pilot = OfflineOperationalV2(client, tenant)
            template = _rows(signal, at, 1)[0]
            for kind, value in [("int64", 2**53 + 1), ("bool", True), ("string", "0012"), ("json", {"a": "β"}), ("float64", 10.5)]:
                row = dict(template, event_uid="original", value_type=kind, value=value)
                assert not (await client.write_operational_observations(tenant, [row])).failures
                plan = await pilot.compare(signal, kind)
                assert plan["source_rows"] == 1 and not plan["equal"] and plan["verified_rows"] == 0
                with pytest.raises(PilotError, match="SOURCE_CHANGED"):
                    await pilot.compare(signal, kind, apply_checksum="0" * 64)
                done = await pilot.compare(signal, kind, apply_checksum=plan["source_sha256"])
                assert done["equal"] and done["source_sha256"] == plan["source_sha256"]
                assert await pilot.compare(signal, kind, apply_checksum=plan["source_sha256"]) == done
                assert await pilot.compare(signal, kind) == done
            # A shadow-only write does not change v1. Do not claim a reversible cutover afterwards.
            await pilot.write(signal, "int64", [dict(_rows(signal, at, 1)[1], event_uid="new",
                              resource_id=row["resource_id"], connection_id=row["connection_id"])])
            with pytest.raises(PilotError, match="UNEXPECTED_V2_ROWS"):
                await pilot.compare(signal, "int64")
            page = await TDengineHistoryRepository(client).query_raw(
                tenant, signal_id=signal, start=at, end=at + timedelta(seconds=1),
                value_type="int64", active_epoch=2, strict_epoch=True, limit=10,
            )
            assert [(p.event_uid, p.value) for p in page.items] == [("original", 2**53 + 1)]
        finally:
            await client.drop_database(db, confirm=True)


@pytest.mark.asyncio
async def test_interrupted_copy_requires_current_source_and_only_retries_missing_rows(monkeypatch):
    tenant, signal = uuid4(), uuid4()
    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=4)
    rows = [dict(row, event_uid=f"short-{i}", event_time=at + timedelta(milliseconds=i))
            for i, row in enumerate(_rows(signal, at, 130))]
    async with TDEngineClient(os.environ["FACTORIX_TDENGINE_DSN"]) as client:
        db = await client.ensure_operational_schema(tenant)
        try:
            pilot = OfflineOperationalV2(client, tenant)
            assert not (await client.write_operational_observations(tenant, rows[:130])).failures
            plan = await pilot.compare(signal, "int64")
            assert plan["source_rows"] == 130 and plan["verified_rows"] == 0
            send = client.write_batch

            async def cut_after_first_page(database, items):
                assert len(items) == 130
                assert not (await send(database, items[:128])).failures
                raise TimeoutError("interrupted copy")

            async def apply():
                return await pilot.compare(signal, "int64", apply_checksum=plan["source_sha256"])

            with monkeypatch.context() as patch:
                patch.setattr(client, "write_batch", cut_after_first_page)
                with pytest.raises(TimeoutError, match="interrupted copy"):
                    await apply()
            partial = await pilot.compare(signal, "int64")
            assert partial["verified_rows"] == 128 and not partial["equal"]
            assert partial["source_sha256"] == plan["source_sha256"]

            async def race_with_legacy_writer(database, items):
                assert len(items) == 2
                result = await send(database, items)
                # A concurrent source writer violates the offline prerequisite.
                with monkeypatch.context() as writer:
                    writer.setattr(client, "write_batch", send)
                    assert not (await client.write_operational_observations(tenant, rows[130:])).failures
                return result

            with monkeypatch.context() as patch:
                patch.setattr(client, "write_batch", race_with_legacy_writer)
                with pytest.raises(PilotError, match="SOURCE_CHANGED_DURING_COPY"):
                    await apply()
            with pytest.raises(PilotError, match="^SOURCE_CHANGED$"):
                await apply()
            fresh = await pilot.compare(signal, "int64")
            assert fresh["source_rows"] == 131 and fresh["verified_rows"] == 130
            assert not fresh["equal"] and fresh["source_sha256"] != plan["source_sha256"]
            done = await pilot.compare(signal, "int64", apply_checksum=fresh["source_sha256"])
            assert done["equal"] and done["verified_rows"] == 131
            assert done["source_sha256"] == fresh["source_sha256"]
            # v1 stores at most 64 characters. If two distinct originals have the same
            # surviving UID, copying cannot recover their identities.
            collision = uuid4()
            assert not (await client.write_operational_observations(tenant, _rows(collision, at, 1))).failures
            with pytest.raises(PilotError, match="UID_CONFLICT"):
                await pilot.compare(collision, "int64")
            assert not (await pilot.read(collision, "int64")).rows
        finally:
            await client.drop_database(db, confirm=True)
