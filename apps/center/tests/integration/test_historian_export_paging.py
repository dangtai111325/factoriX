"""Actual PostgreSQL paging on local observations and a Center mirror with identical timestamps."""

import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from uuid import UUID, uuid4

from fastapi import Request
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from apps.center.tests.integration.test_edge_review_integration import (
    _map_signal, _pg, _seed_replica_peer, _seed_tenant, _sql,
)
from factorix.modules import historian_service as history
from factorix.modules import historian_sources as sources
from factorix.modules import history_repository
from factorix.platform.db import ensure_observation_partitions
from factorix.platform.errors import AppError
from factorix.transport.http.routers.storage.historian import _while_connected


async def _actor(db, tenant):
    actor = uuid4()
    await _sql(db, """
        INSERT INTO admin_accounts(id, tenant_id, login, email, password_hash, created_at)
        VALUES (:actor, :tenant, :login, :email, 'unused', now())
    """, tenant=tenant, actor=actor, login=actor.hex, email=f"{actor.hex}@example.invalid")
    return actor


async def _assert_retry_after_disconnect(db, tenant, job_id, artifact, monkeypatch):
    actor = await _actor(db, tenant)
    inserted = asyncio.Event()
    persist = history.execute

    async def pause_after_write(*args):
        await persist(*args)
        inserted.set()
        await asyncio.Event().wait()

    async def receive():
        await inserted.wait()
        return {"type": "http.disconnect"}

    async def submit(checkpoint):
        return await history.retry_export_job(db, tenant, actor, job_id, checkpoint=checkpoint)

    request = Request({"type": "http"}, receive=receive)
    with monkeypatch.context() as patcher:
        patcher.setattr(history, "execute", pause_after_write)
        with pytest.raises(AppError) as aborted:
            async with db.begin_nested():
                await asyncio.wait_for(_while_connected(request, submit), timeout=5)
        assert inserted.is_set() and aborted.value.code == "EXPORT_CANCELLED"
    ids = await _sql(db, "SELECT id FROM export_jobs WHERE tenant_id = :t", t=tenant)
    assert ids.scalars().all() == [job_id]
    again = await history.retry_export_job(db, tenant, actor, job_id)
    new_id = UUID(again["id"])
    assert new_id != job_id and again["status"] == "COMPLETED"
    assert (await _sql(db, "SELECT requested_by FROM export_jobs WHERE id=:id", id=new_id)).scalar_one() == actor
    assert (await history.download_export_csv(db, tenant, new_id))[0] == artifact


@pytest.mark.asyncio
async def test_export_pages_preserve_mirror_epoch_and_same_time_events(monkeypatch):
    tenant, edge, sender, signal, mapped = (uuid4() for _ in range(5))
    start = datetime.now(timezone.utc).replace(microsecond=123456)
    end = start + timedelta(seconds=5)
    monkeypatch.setattr(history, "MAX_ROWS", 2)
    monkeypatch.setattr(history_repository, "get_history_provider", lambda: None)
    monkeypatch.setattr(history, "get_history_provider", lambda: None)
    params = dict(tid=tenant, edge=edge, otid=sender, source=signal, mapped=mapped)
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        await _map_signal(db, tenant, edge, sender, signal, mapped)
        await _seed_replica_peer(db, tid=tenant, origin=edge, origin_tenant=sender)
        await _sql(db, """
            INSERT INTO replica_origin_epochs (tenant_id, origin_installation_id, origin_tenant_id, current_epoch)
            VALUES (:tid, :edge, :otid, 8)
        """, **params)
        await _sql(db, """
            INSERT INTO replica_source_capabilities (tenant_id, mapped_source_id, effective_mode)
            VALUES (:tid, :mapped, 'FULL_HISTORY')
        """, **params)
        for n in (2, 4, 1, 3):
            await _sql(db, """
                INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                    stream_kind, event_key, event_time, value_type, value_json, source_quality, content_hash)
                VALUES (:tid, :mapped, :edge, 8, 'signal_operational', :ek, :stamp, 'float64',
                    CAST(:payload AS jsonb), 'GOOD', 'fixture')
            """, **params, ek=f"sample-{n}", stamp=start if n < 4 else start + timedelta(microseconds=1),
                payload=json.dumps({"v": n}))
        owner = await _actor(db, tenant)
        job = await history.create_export_job(db, tenant, owner, {
            "format": "csv", "sources": [str(mapped)], "start": start.isoformat(), "end": end.isoformat(),
        })
        assert job["data_epoch"] == 1 and job["row_count"] == 4 and job["truncated_series"] == []
        job_id = UUID(job["id"])
        artifact, _ = await history.download_export_csv(db, tenant, job_id)
        data = list(csv.DictReader(io.StringIO(artifact)))
        assert [int(r["value"]) for r in data] == [1, 2, 3, 4]
        assert {r["data_epoch"] for r in data} == {"8"}
        assert data[-1]["timestamp"].endswith(".123457Z") and data[0]["timestamp"].endswith(".123456Z")

        await _assert_retry_after_disconnect(db, tenant, job_id, artifact, monkeypatch)
        with pytest.raises(AppError) as rejected:
            await history.cancel_export_job(db, tenant, owner, job_id)
        assert rejected.value.code == "EXPORT_NOT_CANCELLABLE"
        assert (await history.download_export_csv(db, tenant, job_id))[0] == artifact

        await ensure_observation_partitions(db, today=start.date())
        for n in range(4):
            await _sql(db, """
                INSERT INTO observations (id, tenant_id, resource_id, signal_id, event_uid, event_time, received_time,
                    value_type, value_json, quality, origin, config_revision, provenance_json)
                VALUES (gen_random_uuid(), :tid, gen_random_uuid(), :source, :ek, :stamp, :stamp, 'float64',
                    CAST(:payload AS jsonb), 'GOOD', 'TEST', 1, '{}')
            """, **params, ek=f"point-{n}", stamp=start, payload=json.dumps({"v": n}))
        src = sources.SeriesSource("signal", str(signal), signal_id=signal)
        first = await history._pg_signal_points(db, tenant, src, start, end, 2)
        assert first["truncated"] and first["next_cursor"]
        second = await history._pg_signal_points(db, tenant, src, start, end, 2, first["next_cursor"])
        assert not second["truncated"] and second["next_cursor"] is None
        assert {row["event_uid"] for row in first["points"] + second["points"]} == {f"point-{n}" for n in range(4)}


async def _job(db, tenant, owner, status, *, expired=False, source=None):
    job_id = uuid4()
    await _sql(db, """
        INSERT INTO export_jobs (id, tenant_id, requested_by, query_json, status, created_at, expires_at, csv_text)
        VALUES (:id, :tenant, :owner, CAST(:spec AS jsonb), :status, now(), :expires, :artifact)
    """, id=job_id, tenant=tenant, owner=owner, status=status, spec=json.dumps({"sources": [str(source or uuid4())]}),
        expires=(datetime.now(timezone.utc) - timedelta(hours=1)) if expired else None,
        artifact="preserved" if status in {"READY", "COMPLETED"} else None)
    return job_id


@pytest.mark.asyncio
async def test_cancel_is_scoped_idempotent_and_cannot_rewrite_terminal_jobs():
    tenant = uuid4()
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        owner, other = await _actor(db, tenant), await _actor(db, tenant)
        for status in ["PENDING", "RUNNING"]:
            job_id = await _job(db, tenant, owner, status)
            for wrong_tenant, actor in [(tenant, other), (uuid4(), owner)]:
                with pytest.raises(AppError) as denied:
                    await history.cancel_export_job(db, wrong_tenant, actor, job_id)
                assert denied.value.status == 404
            assert (await history.get_export_job(db, tenant, job_id))["status"] == status
            cancelled = await history.cancel_export_job(db, tenant, owner, job_id)
            assert cancelled["status"] == "CANCELLED" and cancelled["completed_at"] and not cancelled["download_url"]
            assert await history.cancel_export_job(db, tenant, owner, job_id) == cancelled
        for status in ["READY", "COMPLETED", "FAILED", "EXPIRED", "RUNNING"]:
            job_id = await _job(db, tenant, owner, status, expired=status == "RUNNING")
            with pytest.raises(AppError) as conflict:
                await history.cancel_export_job(db, tenant, owner, job_id)
            assert conflict.value.status == 409 and conflict.value.code == "EXPORT_NOT_CANCELLABLE"
            row = await _sql(db, "SELECT status, completed_at FROM export_jobs WHERE id=:id", id=job_id)
            assert row.one() == (status, None)
            if status in {"READY", "COMPLETED"}:
                assert (await history.download_export_csv(db, tenant, job_id))[0] == "preserved"
        # A known mirror without an active grant is inaccessible even to the owner.
        mapped = uuid4()
        await _map_signal(db, tenant, uuid4(), uuid4(), uuid4(), mapped)
        job_id = await _job(db, tenant, owner, "PENDING", source=mapped)
        for operation in (history.cancel_export_job, history.retry_export_job):
            with pytest.raises(AppError) as denied:
                await operation(db, tenant, owner, job_id)
            assert denied.value.status == 404
        assert (await _sql(db, "SELECT status FROM export_jobs WHERE id=:id", id=job_id)).scalar_one() == "PENDING"


@pytest.mark.asyncio
async def test_cancel_waiting_for_another_session_cannot_overwrite_its_completed_result():
    tenant = uuid4()
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as writer, AsyncSession(engine) as client:
            await _seed_tenant(writer, tenant)
            owner = await _actor(writer, tenant)
            job_id = await _job(writer, tenant, owner, "RUNNING")
            await writer.commit()
            await _sql(writer, """
                UPDATE export_jobs SET status='COMPLETED', completed_at=now(), csv_text='complete' WHERE id=:id
            """, id=job_id)
            pid = (await _sql(client, "SELECT pg_backend_pid()")).scalar_one()
            pending = asyncio.create_task(history.cancel_export_job(client, tenant, owner, job_id))
            try:
                # Observe the lock instead of assuming the tasks ran in the intended order.
                async with asyncio.timeout(5):
                    while not (await _sql(writer, """
                        SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))
                    """, pid=pid)).scalar_one():
                        await asyncio.sleep(0.01)
                await writer.commit()
                with pytest.raises(AppError) as conflict:
                    await asyncio.wait_for(pending, timeout=5)
                assert conflict.value.code == "EXPORT_NOT_CANCELLABLE"
                await client.rollback()
                assert (await history.download_export_csv(writer, tenant, job_id))[0] == "complete"
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    finally:
        async with AsyncSession(engine) as cleanup:
            await _sql(cleanup, "DELETE FROM export_jobs WHERE tenant_id=:tid", tid=tenant)
            await _sql(cleanup, "DELETE FROM admin_accounts WHERE tenant_id=:tid", tid=tenant)
            await _sql(cleanup, "DELETE FROM tenants WHERE id=:tid", tid=tenant)
            await cleanup.commit()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["json", "csv"])
async def test_large_export_is_streamed_in_one_transaction_or_rolled_back(monkeypatch, fmt):
    from factorix.modules import historian_export as output

    start = datetime.now(timezone.utc)
    tenant = uuid4()
    name = 'Flow "sample", pressure\nΔ'
    payload = {"sources": [str(uuid4())], "format": fmt, "range": "1h", "title": 'Report "Δ"'}
    events = 5000
    value = 'μ"\\,' * 60
    original = output.stream_insert
    lengths = []
    abort = False

    async def page(session, tenant_id, query, **kwargs):
        parity = int(bool(query.get("cursor")))
        points = [{"ts": (start + timedelta(microseconds=i)).isoformat(), "value": value + str(i),
                   "quality": "GOOD"} for i in range(parity, events, 2)]
        return {"mode": "operational", "start": query["start"], "end": query["end"],
                "next_cursor": None if parity else "second",
                "series_list": [{"series_key": payload["sources"][0], "display_name": name, "points": points}]}

    async def watch(session, values, chunks, checkpoint):
        def instrument():
            for chunk in chunks:
                lengths.append(len(chunk))
                yield chunk
                if abort:
                    raise AppError(499, "EXPORT_CANCELLED", "Cancelled during transfer.")
        await original(session, values, instrument(), checkpoint)

    monkeypatch.setattr(history, "query_historian", page)
    monkeypatch.setattr(output, "stream_insert", watch)
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        owner = await _actor(db, tenant)
        job = await history.create_export_job(db, tenant, owner, payload)
        assert job["byte_size"] > output.STREAM_AFTER_BYTES
        assert len(lengths) > 2 and max(lengths) <= 2 * output.CHUNK_BYTES + 1
        job_id = UUID(job["id"])
        artifact, _ = await history.download_export_csv(db, tenant, job_id)
        assert job["byte_size"] == len(artifact.encode("utf-8")) == sum(lengths)
        staged, _ = await history.download_export_csv(db, tenant, job_id, stream_large=True)
        assert isinstance(staged, output.DownloadFile)
        try:
            parts = [block async for block in staged.blocks()]
            assert len(parts) > 1 and max(map(len, parts)) <= output.CHUNK_BYTES
            assert b"".join(parts).decode("utf-8") == artifact
        finally:
            staged.close()
        records = json.loads(artifact)["rows"] if fmt == "json" else list(csv.DictReader(io.StringIO(artifact)))
        assert [r["value"] for r in records] == [value + str(i) for i in range(events)]
        assert {r["signal_key"] for r in records} == {name}
        abort = True
        with pytest.raises(AppError) as cancelled:
            async with db.begin_nested():
                await history.create_export_job(db, tenant, owner, payload)
        assert cancelled.value.code == "EXPORT_CANCELLED"
        result = await _sql(db, "SELECT id FROM export_jobs WHERE tenant_id=:tid", tid=tenant)
        assert result.scalars().all() == [job_id]
