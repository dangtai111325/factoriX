"""D/E acceptance against the durable queue. Only isolated PostgreSQL and synthetic receivers."""

import asyncio
import errno
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_outputs import service, worker
from factorix.application.integration_access.postgres import access_for_admin
from factorix.application.integration_metrics import Metrics
from factorix.application.data_api import signal_reader
from factorix.application.reports import catalog, definitions, engine as report_engine, jobs, worker as reports
from factorix.application.reports.calculations import Reading
from factorix.application.reports.contracts import Period, Template, TemplateEdit
from factorix.transport.http import integration_metrics as middleware
from factorix.transport.http.data_api_v1 import public_api
from factorix.transport.http.deps import db_session
from factorix.application.integration_outputs.contracts import OutputInput, OutputState
from factorix.application.integration_outputs.transport import Result
from factorix.platform.errors import AppError


@pytest_asyncio.fixture
async def lab(monkeypatch):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    monkeypatch.setattr(service, "resolve", AsyncMock(return_value="192.0.2.1"))
    tenant, node, asset_type, asset, point = (uuid4() for _ in range(5))
    params = dict(tenant=tenant, node=node, asset_type=asset_type, asset=asset, point=point, code=tenant.hex[:12])
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            for sql in (
                """INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES(1,:node,'EDGE','Synthetic') ON CONFLICT(singleton_id) DO UPDATE
                SET installation_id=excluded.installation_id,role='EDGE'""",
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,:code,'Synthetic',now())",
                "INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:asset_type,:tenant,'machine','Machine','ASSET')",
                """INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at)
                VALUES(:asset,:tenant,:asset_type,'machine','Machine',now(),now())""",
                """INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,
                status,version,created_at,updated_at) VALUES(:point,:tenant,:asset,'temp','Temperature',
                'float64','COLLECTED','ACTIVE',1,now(),now())""",
            ):
                await conn.execute(text(sql), params)
            actor = uuid4()
            await conn.execute(text('''INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,full_name,role,created_at)
                VALUES(:actor,:tenant,:code,:email,'synthetic-unused','Fixture','ADMINISTRATOR',now())'''),
                {**params, "actor": actor, "email": params["code"] + "@example.invalid"})
            factory = async_sessionmaker(conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
            yield SimpleNamespace(factory=factory, tenant=tenant, node=node, point=point, actor=actor)
        finally:
            await transaction.rollback()
    await engine.dispose()


def owner(session, lab):
    return service.OutputService(session, lab.tenant, lab.node)


async def output_for(lab, name, kind="webhook", trigger="periodic", **policy):
    scope = Scope(frozenset({"values.read"}), frozenset({Grant(lab.node, "signal", lab.point)}))
    draft = OutputInput(
        name=name, kind=kind, endpoint="mqtts://broker.example:8883" if kind == "mqtt" else "https://sink.example/events",
        topic=f"factorix/{lab.node}/{name}" if kind == "mqtt" else None, trigger=trigger,
        interval_ms=1000, scope=scope.to_dict(), point_ids=[lab.point], **policy,
    )
    async with lab.factory.begin() as session:
        service = owner(session, lab)
        item, _ = await service.create(draft)
        return await service.set_state(item.id, OutputState(state="ACTIVE", revision=1))


def state(lab, value, quality="GOOD"):
    data = dict(point_id=str(lab.point), origin_id=str(lab.node), epoch=1, quality=quality, freshness="FRESH",
                usable=quality == "GOOD", reason=None, value=value, unit="C")
    return SimpleNamespace(**data, model_dump=lambda **kwargs: data)


async def tick(lab, oid, *, retry=False):
    async with lab.factory.begin() as session:
        await session.execute(text("UPDATE integration_outputs SET next_read_at=now() WHERE id=:oid"), {"oid": oid})
        if retry:
            await session.execute(text("""UPDATE integration_deliveries SET next_attempt_at=now()
                                      WHERE output_id=:oid AND status='PENDING'"""), {"oid": oid})
    await worker._work(oid, lab.factory)


@pytest.mark.asyncio
async def test_d02_on_change_quality_only_and_periodic(monkeypatch, lab):
    item = await output_for(lab, "quality", kind="mqtt", trigger="change")
    capture = AsyncMock(return_value=Result("SUCCESS"))
    monkeypatch.setattr(worker, "deliver", capture)
    read = AsyncMock(return_value=[state(lab, 80)])
    monkeypatch.setattr(worker, "read_points", read)
    await tick(lab, item.id)
    await tick(lab, item.id)
    assert capture.await_count == 1
    read.return_value = [state(lab, 80, "UNCERTAIN")]
    await tick(lab, item.id)
    assert capture.await_count == 2
    samples = [json.loads(call.args[1])["items"][0] for call in capture.await_args_list]
    assert [item["quality"] for item in samples] == ["GOOD", "UNCERTAIN"]
    assert samples[0]["value"] == samples[1]["value"] == 80
    periodic = await output_for(lab, "periodic", kind="mqtt")
    await tick(lab, periodic.id)
    await tick(lab, periodic.id)
    assert capture.await_count == 4
    assert capture.await_args_list[-2].args[3] != capture.await_args_list[-1].args[3]


@pytest.mark.asyncio
async def test_d04_outage_capped_latest_on_recovery(monkeypatch, lab):
    item = await output_for(lab, "latest", kind="mqtt")
    capture = AsyncMock(return_value=Result("RETRY", "BROKER_UNAVAILABLE"))
    monkeypatch.setattr(worker, "deliver", capture)
    read = AsyncMock(return_value=[state(lab, 1)])
    monkeypatch.setattr(worker, "read_points", read)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        await session.execute(text("""UPDATE integration_deliveries SET next_attempt_at=now()+interval '1 hour',created_at=now()-interval '10 minutes'
            WHERE output_id=:oid AND status='PENDING'"""), {"oid": item.id})
    for value in range(2, 9):
        read.return_value = [state(lab, value)]
        await tick(lab, item.id)
    assert capture.await_count == 1
    async with lab.factory.begin() as session:
        current = await owner(session, lab).get(item.id)
        assert current.pending == 1
        await session.execute(text("""UPDATE integration_deliveries
            SET created_at=now()-interval '10 minutes', next_attempt_at=now(), updated_at=now()
            WHERE output_id=:oid AND status='PENDING'"""), {"oid": item.id})
    capture.return_value = Result("SUCCESS")
    read.return_value = [state(lab, 9)]
    await tick(lab, item.id)
    actual = json.loads(capture.await_args.args[1])["items"][0]["value"]
    assert actual == 9, f"Recovery delivered stale value {actual} before latest value 9"
    async with lab.factory.begin() as session:
        history = (await owner(session, lab).deliveries(item.id, limit=20, after=None))[0]
        assert sum(d.status == "SUCCESS" for d in history) == 1
        assert any(d.status == "CANCELLED" and d.attempts == 1 and d.last_error == "SUPERSEDED" for d in history)


@pytest.mark.asyncio
async def test_d07_paused_and_resumed_route_cannot_replay_previous_generation(monkeypatch, lab):
    item = await output_for(lab, "changing")
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 5)]))
    monkeypatch.setattr(service, "read_points", AsyncMock(return_value=[state(lab, 5)]))
    sender = AsyncMock(return_value=Result("RETRY", "HTTP_RETRY", 503))
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        pending = (await dest.deliveries(item.id, limit=10, after=None))[0][0]
        paused = await dest.set_state(item.id, OutputState(state="PAUSED", revision=item.revision))
        assert paused.pending == 0
        await dest.set_state(item.id, OutputState(state="ACTIVE", revision=paused.revision))
        with pytest.raises(AppError):
            await dest.replay(item.id, pending.id)
        old = (await dest.deliveries(item.id, limit=10, after=None))[0][0]
        assert old.status == "CANCELLED" and old.last_error == "STATE_CHANGED"
    sender.return_value = Result("SUCCESS")
    await tick(lab, item.id)
    assert sender.await_args.args[3] != pending.event_id


@pytest.mark.asyncio
async def test_e06_slow_receiver_does_not_block_other_destination_and_replay_is_fenced(monkeypatch, lab):
    first, second = await output_for(lab, "slow"), await output_for(lab, "fast")
    read = AsyncMock(return_value=[state(lab, 10)])
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(service, "read_points", read)
    started, resume = asyncio.Event(), asyncio.Event()

    async def send(output, *args):
        if output["id"] == first.id:
            started.set()
            await resume.wait()
            return Result("FAILED", "HTTP_REJECTED", 403)
        return Result("SUCCESS", http_status=204)

    monkeypatch.setattr(worker, "deliver", send)
    blocked = asyncio.create_task(worker._work(first.id, lab.factory))
    try:
        await asyncio.wait_for(started.wait(), 3)
        await asyncio.wait_for(worker._work(second.id, lab.factory), 3)
        async with lab.factory.begin() as session:
            assert (await owner(session, lab).get(second.id)).last_success_at is not None
            assert (await owner(session, lab).get(first.id)).pending == 1
    finally:
        resume.set()
        await blocked
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        failed = (await dest.deliveries(first.id, limit=10, after=None))[0][0]
        assert failed.status == "FAILED" and failed.attempt_history[0].http_status == 403
        assert failed.body_retained is True and "envelope" not in failed.model_dump()
        with pytest.raises(AppError):
            await dest.replay(second.id, failed.id)
        read.side_effect = AppError(403, "OUTPUT_SCOPE_CHANGED", "Access changed.")
        with pytest.raises(AppError):
            await dest.replay(first.id, failed.id)
        read.side_effect = None
        replay = await dest.replay(first.id, failed.id)
        assert replay.replay and replay.event_id == failed.event_id
        await session.execute(text("UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id"),
                              {"id": first.id})
    recovered = AsyncMock(return_value=Result("SUCCESS", http_status=204))
    monkeypatch.setattr(worker, "deliver", recovered)
    await worker._work(first.id, lab.factory)
    assert json.loads(recovered.await_args.args[1])["replay"] is True
    assert recovered.await_args.args[3] == failed.event_id


@pytest.mark.asyncio
@pytest.mark.parametrize("after_send", [False, True])
async def test_e07_expired_lease_recovers_same_event_and_fences_stale_worker(monkeypatch, lab, after_send):
    item = await output_for(lab, "restart")
    read = AsyncMock(return_value=[state(lab, 11)])
    monkeypatch.setattr(worker, "read_points", read)
    effects, attempts = set(), []

    async def receiver(output, raw, credentials, event, delivery, attempt):
        effects.add(event)
        attempts.append(attempt)
        return Result("SUCCESS", http_status=204)

    monkeypatch.setattr(worker, "deliver", receiver)
    async with lab.factory.begin() as session:
        row = await owner(session, lab).lock(item.id)
        await worker._sample(session, row)
        first = await worker._claim(session, row)
        raw, auth = await worker._prepare(session, row, first)
        await session.execute(text("UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id"),
                              {"id": item.id})
    if after_send:
        await receiver(row, raw, auth, first["event_id"], first["id"], first["lease_id"])
    await worker._work(item.id, lab.factory)
    assert len(attempts) == int(after_send)
    async with lab.factory.begin() as session:
        await session.execute(text("UPDATE integration_deliveries SET lease_until=now()-interval '1 second' WHERE id=:id"),
                              {"id": first["id"]})
    await worker._work(item.id, lab.factory)
    async with lab.factory.begin() as session:
        await worker._finish(session, first, Result("FAILED", "STALE_WORKER"))
        result = (await owner(session, lab).deliveries(item.id, limit=10, after=None))[0][0]
        assert result.status == "SUCCESS" and result.attempts == 2
        by_attempt = {entry.id: entry for entry in result.attempt_history}
        assert by_attempt[first["lease_id"]].reason == "LEASE_EXPIRED"
        assert any(entry.id != first["lease_id"] and entry.status == "SUCCESS" for entry in result.attempt_history)
        assert effects == {first["event_id"]} and len(attempts) == 1 + int(after_send)


@pytest.mark.asyncio
async def test_l15_integration_report_counts_frames_requests_attempts_and_percentiles(monkeypatch, lab):
    metrics = Metrics()
    monkeypatch.setattr(middleware, "metrics", metrics)
    principal = SimpleNamespace(tenant_id=lab.tenant, installation_id=lab.node)
    secret = "synthetic-value-must-not-appear"

    async def app(scope, receive, send):
        scope["state"] = {"integration_principal": principal}
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": secret})
        else:
            await send({"type": "http.response.start", "status": 403})
            await send({"type": "http.response.body", "body": secret.encode()})

    wrapped = middleware.IntegrationMetrics(app)
    for _ in range(3):
        await wrapped({"type": "websocket", "path": "/api/integration/v1/stream"}, AsyncMock(), AsyncMock())
    await wrapped({"type": "http", "path": "/api/integration/v1/points/latest"}, AsyncMock(), AsyncMock())
    metrics.record(principal, "webhook", "attempt", False, 12, 15)
    metrics.record(principal, "webhook", "attempt", True, 12, 85, retry=True)
    metrics.record(principal, "mqtt", "attempt", False, 48, 350)
    metrics.record(principal, "mqtt", "attempt", True, 48, 1050, retry=True)
    assert not metrics.active_sockets
    items = metrics.take()
    start = items[0][0][2]
    async with lab.factory.begin() as session:
        await metrics.flush(session, items)
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        (source,) = (await catalog.sources(session, ctx, kind="operational_metric"))[0]
        period = Period.model_validate({"from": start, "to": start + timedelta(minutes=1), "timezone": "UTC"})
        rows, spans = await report_engine.metrics(session, ctx, source, period)
        counters = {row["metric"]: row["value"] for row in rows}
        assert counters["wss.session.succeeded"] == counters["wss.frame.succeeded"] == 3
        assert counters["api.latest.failed"] == 1
        assert counters["webhook.attempt.failed"] == counters["webhook.attempt.retries"] == 1
        assert counters["webhook.attempt.succeeded"] == 1 and counters["webhook.attempt.bytes_sent"] == 24
        assert counters["webhook.attempt.p95_upper_ms"] == 100
        assert counters["mqtt.attempt.p99_upper_ms"] == 2000
        assert secret not in json.dumps(rows) and len(spans) == 1


async def report_job(lab, monkeypatch, *, notify=False):
    monkeypatch.setattr(signal_reader, "history_state", lambda: {"history": True})
    monkeypatch.setattr(reports, "session_factory", lambda: lab.factory)
    draft = Template.model_validate(dict(
        name="Synthetic temperature", template_kind="production", timezone="UTC", scope={},
        blocks=[dict(id=uuid4(), title="Temperature", kind="kpi", calculation="value", decimals=1,
                     bindings=[dict(source_id=lab.point, origin_id=lab.node, kind="signal", schema_revision=1,
                                    mode="operational", method="sample_mean", max_gap_ms=60000)])],
    ))
    end = datetime.now(UTC).replace(microsecond=0)
    period = Period.model_validate({"from": end - timedelta(minutes=1), "to": end, "timezone": "UTC"})
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        saved = await definitions.save(session, ctx, "templates", draft)
        destination = None
        if notify:
            dest = owner(session, lab)
            item, _ = await dest.create(OutputInput(
                name="Completion", kind="webhook", endpoint="https://sink.example/events", trigger="report",
                interval_ms=1000, point_ids=[], scope={"report_ids": [str(saved["id"])]},
            ))
            destination = await dest.set_state(item.id, OutputState(state="ACTIVE", revision=1))
            updated = TemplateEdit.model_validate({**draft.payload(), "expected_revision": saved["revision"],
                                                   "destination_ids": [destination.id]})
            await definitions.save(session, ctx, "templates", updated, ident=saved["id"])
        template = await definitions.get(session, lab.tenant, "templates", saved["id"])
        job = await jobs.enqueue(session, ctx, template, period, request_key="same-request")
        assert job["id"] == (await jobs.enqueue(session, ctx, template, period, request_key="same-request"))["id"]
    monkeypatch.setattr(report_engine, "read", AsyncMock(return_value=[
        Reading(period.start, 80, "GOOD", str(uuid4())),
    ]))
    return job, destination


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["quota", "permission", "history"])
async def test_l16_rejected_render_or_history_timeout_leaves_no_artifact_or_job_duplicate(monkeypatch, lab, failure):
    job, _ = await report_job(lab, monkeypatch)
    if failure == "history":
        monkeypatch.setattr(report_engine, "read", AsyncMock(side_effect=TimeoutError()))
    else:
        def fail_render(*args):
            if failure == "quota":
                raise OSError(errno.ENOSPC, "Synthetic full disk")
            raise PermissionError("Synthetic file permission error")
        monkeypatch.setattr(reports, "render", fail_render)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await reports.process(pool)
        assert not await reports.process(pool)
    async with lab.factory.begin() as session:
        row = (await session.execute(text("SELECT status,issues,lease_id FROM report_runs WHERE id=:id"),
                                     {"id": job["id"]})).one()
        assert row.status == "FAILED" and row.lease_id is None
        assert row.issues[0]["code"] == {
            "history": "REPORT_TIMEOUT", "quota": "REPORT_STORAGE_FULL", "permission": "REPORT_STORAGE_DENIED",
        }[failure]
        assert (await session.execute(text("SELECT count(*) FROM report_artifacts WHERE run_id=:id"),
                                     {"id": job["id"]})).scalar_one() == 0
        assert (await session.execute(text("SELECT count(*) FROM report_runs WHERE tenant_id=:tenant"),
                                     {"tenant": lab.tenant})).scalar_one() == 1


@pytest.mark.asyncio
async def test_l17_webhook_replay_and_repeat_public_reads_only_download_exact_run(monkeypatch, lab):
    job, destination = await report_job(lab, monkeypatch, notify=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await reports.process(pool)
    delivery = AsyncMock(return_value=Result("FAILED", "HTTP_REJECTED", 403))
    monkeypatch.setattr(worker, "deliver", delivery)
    await worker._work(destination.id, lab.factory)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        first = (await dest.deliveries(destination.id, limit=10, after=None))[0][0]
        assert first.event_id == job["id"] and first.status == "FAILED"
        failed = await dest.get(destination.id)
        assert failed.failed == failed.live_failed == 1
        assert failed.last_live_failure_at is not None and failed.last_live_success_at is None
        payload = json.loads(delivery.await_args.args[1])
        assert payload["event"] == "report.completed" and payload["version"] == 1
        assert payload["run_id"] == str(job["id"]) and not payload["test"]
        assert not {"content", "url", "file", "token"} & payload.keys()
        await dest.replay(destination.id, first.id)
        queued = await dest.get(destination.id)
        assert queued.pending == 1 and queued.live_pending == 0
    delivery.return_value = Result("SUCCESS", http_status=204)
    await worker._work(destination.id, lab.factory)
    assert delivery.await_count == 2
    assert delivery.await_args.args[3] == job["id"] and json.loads(delivery.await_args.args[1])["replay"]
    async with lab.factory.begin() as session:
        replayed = await owner(session, lab).get(destination.id)
        assert replayed.last_success_at and replayed.last_live_success_at is None
        access = await access_for_admin(session, lab.tenant)
        scope = Scope(frozenset({"reports.read", "reports.download", "history.read"}), frozenset({
            Grant(lab.node, "report", job["id"]), Grant(lab.node, "signal", lab.point),
        }))
        key = await access.create("Report client", scope, datetime.now(UTC) + timedelta(hours=1))

        async def use_session():
            yield session

        monkeypatch.setitem(public_api.dependency_overrides, db_session, use_session)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=public_api, client=("127.0.0.1", 12345)),
                                     base_url="https://fixture.invalid") as client:
            headers = {"Authorization": "Bearer " + key.token}
            path = f"/reports/{job['id']}"
            for _ in range(3):
                metadata = await client.get(path, headers=headers)
                assert metadata.status_code == 200
                assert metadata.json()["version"] == 1 and metadata.json()["id"] == str(job["id"])
            for kind in ("pdf", "csv"):
                response = await client.get(path + "/download?format=" + kind, headers=headers)
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("application/pdf" if kind == "pdf" else "text/csv")
                digest = (await session.execute(text("SELECT sha256 FROM report_artifacts WHERE run_id=:id AND format=:fmt"),
                                                {"id": job["id"], "fmt": kind})).scalar_one()
                assert hashlib.sha256(response.content).hexdigest() == digest
            assert (await client.get(f"/reports/{uuid4()}/download?format=pdf", headers=headers)).status_code == 404
        assert (await session.execute(text("SELECT count(*) FROM report_runs WHERE tenant_id=:tenant"),
                                     {"tenant": lab.tenant})).scalar_one() == 1
        assert (await session.execute(text("SELECT count(*) FROM integration_deliveries WHERE output_id=:id"),
                                      {"id": destination.id})).scalar_one() == 1


@pytest.mark.asyncio
async def test_d01_authorized_model_field_then_signal_group_and_revocation(monkeypatch, lab):
    from factorix.application.data_api.model_publication import set_model_publication

    model, evaluation = uuid4(), uuid4()
    spec = {"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "key": key, "id": key, "value_type": "number", "mode": "rule", "expr": "1"}
        for key in ("public", "private")
    ]}}
    async with lab.factory.begin() as session:
        await session.execute(text("""
            INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
            VALUES(:model,:tenant,'m','Model','','{}',1,'ACTIVE','STATE','{}',now(),now(),
                CAST(:spec AS jsonb),1000,'RUNNING','')
        """), {"model": model, "tenant": lab.tenant, "spec": json.dumps(spec)})
        point = (await session.execute(text("""
            SELECT point_id FROM integration_model_fields WHERE model_id=:model AND field_path='public'
        """), {"model": model})).scalar_one()
        await set_model_publication(session, tenant_id=lab.tenant, model_id=model, field_id=point,
                                    expected_revision=1, enabled=True)
        await session.execute(text("""
            INSERT INTO model_state(group_id,tenant_id,body_text,sampled_at,errors_json,error_count,
                updated_at,evaluation_id,schema_revision,evaluation_epoch,field_outcomes)
            VALUES (:model,:tenant,:body,:ts,'[]'::jsonb,0,:ts,:ev,1,1,CAST(:outcome AS jsonb))
        """), {"model": model, "tenant": lab.tenant, "ev": evaluation, "ts": datetime.now(UTC),
               "body": json.dumps({"public": 14, "private": 99}),
               "outcome": json.dumps({"public": {"quality": "GOOD"}, "private": {"quality": "GOOD"}})})
        dest = owner(session, lab)
        field = Grant(lab.node, "model_field", model, field_path="public", field_id=str(point))
        draft = OutputInput(
            name="Model", kind="mqtt", endpoint="mqtts://broker.example:8883",
            topic=f"factorix/{lab.node}/model", trigger="periodic", interval_ms=1000,
            scope=Scope(frozenset({"values.read"}), frozenset({field})).to_dict(), point_ids=[point],
        )
        output, _ = await dest.create(draft)
        await dest.set_state(output.id, OutputState(state="ACTIVE", revision=1))
    sender = AsyncMock(return_value=Result("SUCCESS"))
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, output.id)
    payload = json.loads(sender.await_args.args[1])
    assert [item["point_id"] for item in payload["items"]] == [str(point)]
    assert payload["items"][0]["evaluation_id"] == str(evaluation)
    assert payload["items"][0]["value"] == 14 and "private" not in json.dumps(payload)
    async with lab.factory.begin() as session:
        await set_model_publication(session, tenant_id=lab.tenant, model_id=model, field_id=point,
                                    expected_revision=1, enabled=False)
    await tick(lab, output.id)
    assert sender.await_count == 1
    group = await output_for(lab, "group", kind="mqtt")
    await tick(lab, group.id)
    assert sender.await_count == 2
    assert json.loads(sender.await_args.args[1])["items"][0]["point_id"] == str(lab.point)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,trigger", [("webhook", "periodic"), ("mqtt", "change")])
async def test_d04_e03_unchanged_retry_is_preserved_except_when_new_mqtt_snapshot_exists(monkeypatch, lab, kind, trigger):
    item = await output_for(lab, "retry", kind=kind, trigger=trigger)
    read = AsyncMock(return_value=[state(lab, 10)])
    monkeypatch.setattr(worker, "read_points", read)
    sender = AsyncMock(return_value=Result("RETRY", "TRANSPORT_UNAVAILABLE"))
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    original = sender.await_args.args[3]
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_deliveries SET created_at=now()-interval '10 seconds',
                next_attempt_at=now()+interval '1 hour' WHERE output_id=:id
        """), {"id": item.id})
    if kind == "webhook":
        read.return_value = [state(lab, 11)]
    await tick(lab, item.id)
    assert sender.await_count == 1
    async with lab.factory.begin() as session:
        rows = (await owner(session, lab).deliveries(item.id, limit=10, after=None))[0]
        previous = next(row for row in rows if row.event_id == original)
        assert previous.status == "PENDING" and previous.attempts == 1
        assert previous.next_attempt_at > datetime.now(UTC) + timedelta(minutes=30)
    sender.return_value = Result("SUCCESS")
    await tick(lab, item.id, retry=True)
    assert sender.await_args.args[3] == original


@pytest.mark.asyncio
async def test_e03_e06_retry_exhaustion_clears_envelope_and_rejects_replay(monkeypatch, lab):
    item = await output_for(lab, "terminal")
    read = AsyncMock(return_value=[state(lab, 5)])
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(service, "read_points", read)
    sender = AsyncMock(return_value=Result("RETRY", "HTTP_RETRY", 503))
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id
        """), {"id": item.id})
        await session.execute(text("""
            UPDATE integration_deliveries SET attempts=19,next_attempt_at=now() WHERE output_id=:id
        """), {"id": item.id})
    await worker._work(item.id, lab.factory)
    await worker._work(item.id, lab.factory)
    assert sender.await_count == 2
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        failed = (await dest.deliveries(item.id, limit=10, after=None))[0][0]
        assert failed.status == "FAILED" and failed.attempts == 20 and failed.last_error == "HTTP_RETRY"
        assert failed.body_retained is False
        with pytest.raises(AppError):
            await dest.replay(item.id, failed.id)
        assert (await session.execute(text("SELECT envelope FROM integration_deliveries WHERE id=:id"),
                                     {"id": failed.id})).scalar_one() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mqtt", "webhook"])
async def test_d02_deadband_tracks_last_success_across_ticks_and_failures(monkeypatch, lab, kind):
    item = await output_for(lab, "band", kind=kind, trigger="change", deadband=2)
    assert item.deadband == 2 and item.qos == (1 if kind == "mqtt" else None)
    capture = AsyncMock(return_value=Result("SUCCESS"))
    monkeypatch.setattr(worker, "deliver", capture)
    read = AsyncMock()
    monkeypatch.setattr(worker, "read_points", read)
    for value in (80, 81, 82, 83):
        read.return_value = [state(lab, value)]
        await tick(lab, item.id)
    assert capture.await_count == 2
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        row = await output.lock(item.id)
        encrypted = row["last_baseline"]
        assert b'"value":83' not in encrypted
        raw = service.decrypt_secret(service.get_settings().data_key, encrypted)
        assert json.loads(raw)["items"][0]["value"] == 83
        clone, _ = await output.duplicate(item.id)
        assert (clone.qos, clone.deadband) == (item.qos, item.deadband)
    read.return_value = [state(lab, 83, "UNCERTAIN")]
    await tick(lab, item.id)
    assert capture.await_count == 3
    read.return_value = [state(lab, 80, "UNCERTAIN")]
    capture.return_value = Result("FAILED", "BROKER_REJECTED")
    await tick(lab, item.id)
    capture.return_value = Result("SUCCESS")
    await tick(lab, item.id)
    sent = [json.loads(call.args[1])["items"][0] for call in capture.await_args_list]
    assert [s["value"] for s in sent] == [80, 83, 83, 80, 80]
    assert sent[2]["quality"] == "UNCERTAIN"
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        await output.set_state(item.id, OutputState(state="PAUSED", revision=item.revision))
        assert (await output.lock(item.id))["last_baseline"] is None


@pytest.mark.asyncio
async def test_d03_best_effort_never_replays_or_recovers_an_uncertain_publish(monkeypatch, lab):
    item = await output_for(lab, "best", kind="mqtt", qos=0)
    assert item.qos == 0
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 80)]))
    capture = AsyncMock(side_effect=[Result("SUCCESS", "BEST_EFFORT"), Result("RETRY", "TRANSPORT_UNAVAILABLE")])
    monkeypatch.setattr(worker, "deliver", capture)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        assert (await output.get(item.id)).last_error is None
        delivered, _ = await output.deliveries(item.id, limit=20, after=None)
        assert delivered[0].last_error is None
        assert delivered[0].attempt_history[0].reason == "BEST_EFFORT"
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        delivered, _ = await output.deliveries(item.id, limit=20, after=None)
        failed = next(d for d in delivered if d.status == "FAILED")
        assert failed.attempts == 1 and failed.next_attempt_at is None
        with pytest.raises(AppError):
            await output.replay(item.id, failed.id)
        row = await output.lock(item.id)
        await output.test(item.id)
        lease = await worker._claim(session, row)
        await session.execute(text("UPDATE integration_deliveries SET lease_until=now() WHERE id=:id"),
                              {"id": lease["id"]})
        assert await worker._claim(session, row) is None
        result = await session.execute(text("SELECT status,envelope FROM integration_deliveries WHERE id=:id"),
                                       {"id": lease["id"]})
        assert result.one() == ("FAILED", None)


@pytest.mark.asyncio
async def test_d02_d04_transient_retry_cannot_publish_after_return_to_baseline(monkeypatch, lab):
    item = await output_for(lab, "recover", kind="mqtt", trigger="change", deadband=2)
    capture = AsyncMock(side_effect=[Result("SUCCESS"), Result("RETRY", "PUBACK_TIMEOUT", retry_after=90),
                                     Result("SUCCESS")])
    monkeypatch.setattr(worker, "deliver", capture)
    read = AsyncMock(return_value=[state(lab, 80)])
    monkeypatch.setattr(worker, "read_points", read)
    await tick(lab, item.id)
    read.return_value = [state(lab, 83)]
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        previous, _ = await output.deliveries(item.id, limit=10, after=None)
        delayed = next(d for d in previous if d.status == "PENDING")
    read.return_value = [state(lab, 80)]
    await tick(lab, item.id)
    assert capture.await_count == 2
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        records, _ = await output.deliveries(item.id, limit=10, after=None)
        pending = [d for d in records if d.status == "PENDING"]
        assert len(pending) == 1 and pending[0].next_attempt_at == delayed.next_attempt_at
        assert next(d for d in records if d.id == delayed.id).status == "CANCELLED"
    await tick(lab, item.id, retry=True)
    await tick(lab, item.id)
    assert [json.loads(c.args[1])["items"][0]["value"] for c in capture.await_args_list] == [80, 83, 80]
    assert capture.await_args_list[-1].args[3] != delayed.event_id
    monkeypatch.setattr(worker, "read_points", AsyncMock(side_effect=AppError(403, "OUTPUT_SCOPE_CHANGED", "denied")))
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        assert (await output.lock(item.id))["last_baseline"] is None


@pytest.mark.asyncio
async def test_e05_rotate_rejects_busy_stale_and_foreign_then_uses_only_new_secret(lab):
    from factorix.application.integration_outputs.transport import webhook_headers

    item = await output_for(lab, "rotate")
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        with pytest.raises(AppError):
            await output.rotate_secret(item.id, item.revision)
        paused = await output.set_state(item.id, OutputState(state="PAUSED", revision=item.revision))
        row = await output.lock(item.id)
        old = json.loads(service.decrypt_secret(service.get_settings().data_key, row["credential_ciphertext"]))["secret"]
        test = await output.test(item.id)
        with pytest.raises(AppError):
            await output.rotate_secret(item.id, paused.revision)
        lease = await worker._claim(session, row)
        assert lease["id"] == test.id
        with pytest.raises(AppError):
            await output.rotate_secret(item.id, paused.revision)
        await worker._finish(session, lease, Result("SUCCESS"))
        with pytest.raises(AppError):
            await service.OutputService(session, uuid4(), lab.node).rotate_secret(item.id, paused.revision)
        rotated, secret = await output.rotate_secret(item.id, paused.revision)
        assert old != secret and rotated.state == "PAUSED" and rotated.revision == paused.revision + 1
        assert rotated.last_success_at is None and secret not in repr(await output.list_outputs())
        with pytest.raises(AppError):
            await output.rotate_secret(item.id, paused.revision)
        row = await output.lock(item.id)
        assert secret.encode() not in row["credential_ciphertext"]
        await output.test(item.id)
        lease = await worker._claim(session, row)
        raw, credentials = await worker._prepare(session, row, lease)
        assert credentials["secret"] == secret
        args = (raw, lease["event_id"], lease["id"], lease["lease_id"], 100)
        signed = webhook_headers(credentials["secret"], *args)
        assert signed["X-Factorix-Signature"] != webhook_headers(old, *args)["X-Factorix-Signature"]
        await worker._finish(session, lease, Result("SUCCESS"))
        await output.set_state(item.id, OutputState(state="REVOKED", revision=rotated.revision))
        with pytest.raises(AppError):
            await output.rotate_secret(item.id, rotated.revision + 1)
    mqtt = await output_for(lab, "mqtt", kind="mqtt")
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        paused = await output.set_state(mqtt.id, OutputState(state="PAUSED", revision=mqtt.revision))
        with pytest.raises(AppError):
            await output.rotate_secret(mqtt.id, paused.revision)


@pytest.mark.asyncio
async def test_expiry_sweeps_paused_routes_without_refreshing_old_failures(monkeypatch, lab):
    _, route = await report_job(lab, monkeypatch, notify=True)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        paused = await dest.set_state(route.id, OutputState(state="PAUSED", revision=route.revision))
        row = await dest.lock(route.id)
        expired, rejected, fresh = [await service.enqueue(session, row, {}) for _ in range(3)]
        await session.execute(text("""
            UPDATE integration_deliveries SET created_at=now()-interval '25 hours',
                expires_at=now()-interval '1 hour' WHERE id IN (:expired,:rejected)
        """), {"expired": expired.id, "rejected": rejected.id})
        failed_at = (await session.execute(text("""
            UPDATE integration_deliveries SET status='FAILED',last_error='HTTP_REJECTED',
                next_attempt_at=NULL,updated_at=now()-interval '24 hours' WHERE id=:id RETURNING updated_at
        """), {"id": rejected.id})).scalar_one()
        await worker._purge(session)  # No _claim on a paused output.
        assert (await dest.get(route.id)).pending == 1
        assert (await session.execute(text("""
            SELECT status,last_error,envelope,next_attempt_at FROM integration_deliveries WHERE id=:id
        """), {"id": expired.id})).one() == ("FAILED", "EXPIRED", None, None)
        await dest.set_state(route.id, OutputState(state="ACTIVE", revision=paused.revision))
        current = await dest.lock(route.id)
        claimed = await worker._claim(session, current)
        assert claimed["id"] == fresh.id
        await worker._purge(session)
        assert (await session.execute(text("""
            SELECT status,last_error,envelope,updated_at FROM integration_deliveries WHERE id=:id
        """), {"id": rejected.id})).one() == ("FAILED", "HTTP_REJECTED", None, failed_at)
        await session.execute(text("""
            UPDATE integration_deliveries SET updated_at=now()-interval '8 days' WHERE status='FAILED' AND output_id=:id
        """), {"id": route.id})
        assert not await worker._claim(session, current)
        await worker._purge(session)
        assert (await session.execute(text("""
            SELECT id,status FROM integration_deliveries WHERE output_id=:id
        """), {"id": route.id})).all() == [(fresh.id, "SENDING")]


@pytest.mark.asyncio
async def test_e05_paused_report_retains_original_event_and_retries_with_new_key(monkeypatch, lab):
    job, destination = await report_job(lab, monkeypatch, notify=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await reports.process(pool)
    capture = AsyncMock(return_value=Result("RETRY", "HTTP_RETRY", 503))
    monkeypatch.setattr(worker, "deliver", capture)
    await worker._work(destination.id, lab.factory)
    original = capture.await_args.args
    assert original[3] == job["id"]
    async with lab.factory.begin() as session:
        output = owner(session, lab)
        paused = await output.set_state(destination.id, OutputState(state="PAUSED", revision=destination.revision))
        rotated, secret = await output.rotate_secret(destination.id, paused.revision)
        pending, _ = await output.deliveries(destination.id, limit=10, after=None)
        assert len(pending) == 1 and pending[0].revision == rotated.revision and pending[0].status == "PENDING"
        assert pending[0].attempts == 1 and pending[0].event_id == job["id"]
        await output.set_state(destination.id, OutputState(state="ACTIVE", revision=rotated.revision))
    capture.return_value = Result("SUCCESS", http_status=204)
    await tick(lab, destination.id, retry=True)
    assert capture.await_count == 2
    retry = capture.await_args.args
    assert original[1] == retry[1] and original[3:5] == retry[3:5] and original[5] != retry[5]
    assert retry[2]["secret"] == secret and original[2]["secret"] != secret


@pytest.mark.asyncio
@pytest.mark.parametrize("state_change", ["PAUSED", "REVOKED"])
@pytest.mark.parametrize("ack", [True, False])
async def test_output_status_during_publish_preserves_only_transport_evidence(monkeypatch, lab, state_change, ack):
    item = await output_for(lab, "inflight", kind="mqtt")
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 5)]))

    async def publish(*args):
        # Simulate a configuration transaction committing before PUBACK reaches the worker.
        async with lab.factory.begin() as session:
            await owner(session, lab).set_state(item.id, OutputState(state=state_change, revision=item.revision))
        return Result("SUCCESS") if ack else Result("RETRY", "BROKER_TIMEOUT")

    monkeypatch.setattr(worker, "deliver", publish)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        destination = owner(session, lab)
        current = await destination.get(item.id)
        assert current.state == state_change and current.pending == 0
        assert current.last_success_at is None and current.last_error is None
        row, = (await destination.deliveries(item.id, limit=10, after=None))[0]
        assert row.status == ("SUCCESS" if ack else "CANCELLED")
        assert row.attempt_history[0].status == row.status and row.attempts == 1
        assert row.next_attempt_at is None


@pytest.mark.asyncio
async def test_backed_off_queues_do_not_consume_another_destinations_slot(lab, monkeypatch):
    routes = [await output_for(lab, f"blocked-{i}", trigger="change") for i in range(worker._MAX_WORKERS)]
    healthy = await output_for(lab, "healthy", trigger="change")
    read = AsyncMock(return_value=[state(lab, 80)])
    sender = AsyncMock(return_value=Result("SUCCESS"))
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(worker, "deliver", sender)
    async with lab.factory.begin() as session:
        for route in routes:
            output = await owner(session, lab).lock(route.id)
            # An attempted webhook cannot be superseded by the newer unsent snapshot.
            head = await service.enqueue(session, output, worker._payload([state(lab, 79)])[0])
            newer = await service.enqueue(session, output, worker._payload([state(lab, 80)])[0])
            await session.execute(text("""
                UPDATE integration_deliveries SET attempts=1,created_at=now()-interval '3 minutes',
                    next_attempt_at=now()+interval '2 minutes' WHERE id=:id
            """), {"id": head.id})
            await session.execute(text("""
                UPDATE integration_deliveries SET created_at=now()-interval '2 minutes',
                    next_attempt_at=now()-interval '2 minutes' WHERE id=:id
            """), {"id": newer.id})
            await session.execute(text("""
                UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id
            """), {"id": route.id})
        await session.execute(text("""
            UPDATE integration_outputs SET next_read_at=now()-interval '10 seconds' WHERE id=:id
        """), {"id": healthy.id})

    # This fixture shares a single nested PG transaction. Dispatch into a spy
    # and run the selected work outside its parent savepoint.
    chosen = {}
    run = AsyncMock()
    async with lab.factory.begin() as session:
        await worker._dispatch(session, chosen, run)
        await asyncio.gather(*chosen.values())
    run.assert_awaited_once_with(healthy.id)
    assert await worker._work(healthy.id, lab.factory)
    assert sender.await_count == 1
    async with lab.factory.begin() as session:
        result = await owner(session, lab).get(healthy.id)
        assert result.last_live_success_at is not None and result.last_live_failure_at is None
        await session.execute(text("""
            UPDATE integration_deliveries SET updated_at=now()-interval '8 days' WHERE output_id=:oid
        """), {"oid": healthy.id})
        expired = await owner(session, lab).get(healthy.id)
        assert expired.last_live_success_at is None and expired.last_success_at is not None
    # A lease also fences later due messages, even if the latter are tests.
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_deliveries SET status='SENDING',lease_until=now()+interval '5 seconds',
                lease_id=:lease,next_attempt_at=NULL WHERE id=:id
        """), {"lease": uuid4(), "id": head.id})
        await session.execute(text("UPDATE integration_deliveries SET test=true WHERE id=:id"), {"id": newer.id})
        chosen = {healthy.id: None}
        await worker._dispatch(session, chosen, AsyncMock())
        assert set(chosen) == {healthy.id}
        await session.execute(text("""
            UPDATE integration_deliveries SET lease_until=now()+interval '200 milliseconds' WHERE id=:id
        """), {"id": head.id})
        assert await worker._dispatch(session, chosen, AsyncMock()) == 0.2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["webhook", "mqtt"])
async def test_resync_exhausted_change_after_cooldown_uses_fresh_id_and_current_read(monkeypatch, lab, kind):
    item = await output_for(lab, "stationary", kind=kind, trigger="change")
    read = AsyncMock(return_value=[state(lab, 80)])
    sender = AsyncMock(return_value=Result("RETRY", "TRANSPORT_UNAVAILABLE"))
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    original = sender.await_args.args[3]
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_deliveries SET attempts=19,next_attempt_at=now() WHERE output_id=:id
        """), {"id": item.id})
    await tick(lab, item.id)
    assert sender.await_count == 2 and sender.await_args.args[3] == original
    sender.return_value = Result("SUCCESS")
    await tick(lab, item.id)
    assert sender.await_count == 2
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_deliveries SET updated_at=now()-interval '6 minutes' WHERE output_id=:id
        """), {"id": item.id})
        # A successful test neither repairs nor consumes live resynchronization.
        await owner(session, lab).test(item.id)
        await session.execute(text("""
            UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id
        """), {"id": item.id})
    await worker._work(item.id, lab.factory)
    assert sender.await_count == 3 and json.loads(sender.await_args.args[1])["test"]
    read.reset_mock()
    await tick(lab, item.id)
    assert read.await_count >= 2  # Re-read and revalidate on send.
    assert sender.await_count == 4 and sender.await_args.args[3] != original
    current = json.loads(sender.await_args.args[1])
    assert not current["replay"] and not current["test"] and current["items"][0]["value"] == 80
    await tick(lab, item.id)
    assert sender.await_count == 4
    async with lab.factory.begin() as session:
        old = (await session.execute(text("""
            SELECT status,attempts,envelope FROM integration_deliveries WHERE event_id=:event
        """), {"event": original})).one()
        assert tuple(old) == ("FAILED", 20, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,qos,reason", [
    ("webhook", None, "HTTP_REJECTED"), ("mqtt", 0, "TRANSPORT_UNAVAILABLE"),
    ("mqtt", 1, "BROKER_REJECTED"),
])
async def test_resync_never_reopens_best_effort_or_rejected_changes(monkeypatch, lab, kind, qos, reason):
    item = await output_for(lab, "rejected", kind=kind, qos=qos, trigger="change")
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 80)]))
    sender = AsyncMock(return_value=Result("FAILED", reason))
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        await session.execute(text("""
            UPDATE integration_deliveries SET attempts=20,updated_at=now()-interval '1 hour'
            WHERE output_id=:id
        """), {"id": item.id})
    await tick(lab, item.id)
    assert sender.await_count == 1


@pytest.mark.asyncio
async def test_waiting_synthetic_retry_cannot_block_live_head_but_due_probe_has_priority(lab):
    item = await output_for(lab, "probe")
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        probe = await dest.test(item.id)
        row = await dest.lock(item.id)
        live = await service.enqueue(session, row, worker._payload([state(lab, 88)])[0])
        await session.execute(text("""
            UPDATE integration_deliveries SET attempts=1,next_attempt_at=now()+interval '3 minutes'
             WHERE id=:id
        """), {"id": probe.id})
        await session.execute(text("""
            UPDATE integration_outputs SET next_read_at=now()+interval '1 hour' WHERE id=:id
        """), {"id": item.id})
        chosen = {}
        await worker._dispatch(session, chosen, AsyncMock())
        await asyncio.gather(*chosen.values())
        assert set(chosen) == {item.id}
        first = await worker._claim(session, row)
        assert first["id"] == live.id
        await worker._finish(session, first, Result("SUCCESS"))
        assert await worker._claim(session, row) is None

        another = await service.enqueue(session, row, worker._payload([state(lab, 89)])[0])
        await session.execute(text("""
            UPDATE integration_deliveries SET next_attempt_at=now()+
              CASE WHEN test THEN interval '75 milliseconds' ELSE interval '2 minutes' END
             WHERE output_id=:id AND status='PENDING'
        """), {"id": item.id})
        chosen = {}
        assert await worker._dispatch(session, chosen, AsyncMock()) == 0.075 and not chosen
        await session.execute(text("""
            UPDATE integration_deliveries SET next_attempt_at=now() WHERE output_id=:id AND status='PENDING'
        """), {"id": item.id})
        ready = await worker._claim(session, row)
        assert ready["id"] == probe.id and ready["attempts"] == 2
        assert await worker._claim(session, row) is None
        await worker._finish(session, ready, Result("SUCCESS"))
        assert (await worker._claim(session, row))["id"] == another.id


@pytest.mark.asyncio
async def test_mqtt_replacement_keeps_outage_backoff_separate_from_event_attempts(lab, monkeypatch):
    item = await output_for(lab, "interrupted", kind="mqtt")
    instant = datetime.now(UTC)
    monkeypatch.setattr(worker, "datetime", SimpleNamespace(now=lambda tz: instant))
    monkeypatch.setattr(worker, "random", SimpleNamespace(uniform=lambda lower, upper: 1.0))
    sender = AsyncMock(return_value=Result("RETRY", "BROKER_UNAVAILABLE"))
    monkeypatch.setattr(worker, "deliver", sender)
    read = AsyncMock()
    monkeypatch.setattr(worker, "read_points", read)
    delays = []
    for index in range(8):
        read.return_value = [state(lab, index)]
        await tick(lab, item.id, retry=True)
        async with lab.factory.begin() as session:
            deliveries = (await owner(session, lab).deliveries(item.id, limit=20, after=None))[0]
            (pending,) = [row for row in deliveries if row.status == "PENDING"]
            assert pending.attempts == len(pending.attempt_history) == 1
            assert all(row.id == pending.id or row.last_error == "SUPERSEDED" for row in deliveries)
            delays.append((pending.next_attempt_at - instant).total_seconds())
            # This fixture shares a PG transaction. Keep its creation order explicit.
            await session.execute(text("""
                UPDATE integration_deliveries SET created_at=now()-interval '1 minute' * :offset WHERE id=:id
            """), {"offset": 10 - index, "id": pending.id})
    assert delays == [2, 5, 15, 30, 60, 120, 300, 300]
    assert len({call.args[3] for call in sender.await_args_list}) == 8

    read.return_value = [state(lab, 10)]
    await tick(lab, item.id)  # One replacement, then sleep to avoid continuous cancellations.
    async with lab.factory.begin() as session:
        row = await owner(session, lab).lock(item.id)
        assert row["next_read_at"] == instant + timedelta(seconds=300)
        chosen = {}
        await worker._dispatch(session, chosen, AsyncMock())
        assert not chosen
    sender.return_value = Result("SUCCESS")
    read.return_value = [state(lab, 20)]
    await tick(lab, item.id, retry=True)
    assert json.loads(sender.await_args.args[1])["items"][0]["value"] == 20
    assert sender.await_count == 9
    sender.return_value = Result("RETRY", "BROKER_UNAVAILABLE")
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        pending = (await owner(session, lab).deliveries(item.id, limit=2, after=None, status="PENDING"))[0]
        assert len(pending) == 1 and pending[0].next_attempt_at == instant + timedelta(seconds=2)


@pytest.mark.asyncio
async def test_snapshot_backlog_is_bounded_until_prior_bodies_expire(lab, monkeypatch):
    item = await output_for(lab, "saturated")
    sender = AsyncMock(return_value=Result("SUCCESS"))
    monkeypatch.setattr(worker, "deliver", sender)
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 48)]))
    async with lab.factory.begin() as session:
        await session.execute(text("""
            INSERT INTO integration_deliveries(id,tenant_id,output_id,revision,event_id,envelope,
                test,status,last_error,attempts,expires_at)
            SELECT gen_random_uuid(),:tenant,:id,:revision,gen_random_uuid(),decode('01','hex'),
                   false,'FAILED','HTTP_REJECTED',1,now()+interval '1 hour'
              FROM generate_series(1,128)
        """), {"tenant": lab.tenant, "id": item.id, "revision": item.revision})
    await tick(lab, item.id)
    assert sender.await_count == 0
    async with lab.factory.begin() as session:
        full = await owner(session, lab).get(item.id)
        assert full.last_error == "OUTPUT_QUOTA" and full.failed == 128 and full.pending == 0
        await session.execute(text("""
            UPDATE integration_deliveries SET expires_at=now()-interval '1 second' WHERE output_id=:id
        """), {"id": item.id})
        await worker._purge(session)
    await tick(lab, item.id)
    assert sender.await_count == 1
    async with lab.factory.begin() as session:
        current = await owner(session, lab).get(item.id)
        assert current.failed == 128 and current.last_live_success_at and current.last_error is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "failure"), [
    ("mqtt", Result("FAILED", "BROKER_REJECTED")),
    ("webhook", Result("FAILED", "HTTP_REJECTED", 401)),
    ("webhook", Result("FAILED", "HTTP_REJECTED", 403)),
    ("webhook", Result("FAILED", "TLS_REJECTED")),
    ("webhook", Result("FAILED", "ENDPOINT_DENIED")),
])
async def test_configuration_failure_slows_new_snapshots_until_successful_probe(lab, monkeypatch, kind, failure):
    item = await output_for(lab, "configuration", kind=kind)
    read = AsyncMock(return_value=[state(lab, 11)])
    sender = AsyncMock(return_value=failure)
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        stopped = await dest.get(item.id)
        assert stopped.next_read_at == stopped.last_live_failure_at + timedelta(minutes=5)
        assert stopped.live_failed == 1 and stopped.live_pending == 0
        chosen = {}
        await worker._dispatch(session, chosen, AsyncMock())
        assert not chosen
        await dest.test(item.id)  # Explicit testing is never held.
    await worker._work(item.id, lab.factory)
    assert sender.await_count == 2 and json.loads(sender.await_args.args[1])["test"]
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        assert (await dest.get(item.id)).next_read_at == stopped.next_read_at
        await dest.test(item.id)
    sender.return_value = Result("SUCCESS")
    await worker._work(item.id, lab.factory)
    assert sender.await_count == 3 and json.loads(sender.await_args.args[1])["test"]
    async with lab.factory.begin() as session:
        ready = await owner(session, lab).get(item.id)
        assert ready.next_read_at <= datetime.now(UTC) and ready.last_live_success_at is None
    read.return_value = [state(lab, 12)]
    assert await worker._work(item.id, lab.factory)
    assert sender.await_count == 4 and json.loads(sender.await_args.args[1])["items"][0]["value"] == 12


@pytest.mark.asyncio
async def test_manual_replay_releases_only_the_configuration_wait_for_a_failed_snapshot(lab, monkeypatch):
    item = await output_for(lab, "explicit", trigger="change")
    read = AsyncMock(return_value=[state(lab, 12)])
    sender = AsyncMock(return_value=Result("FAILED", "HTTP_REJECTED", 403))
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(service, "read_points", read)
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        failed = (await dest.deliveries(item.id, limit=1, after=None))[0][0]
        assert (await dest.get(item.id)).next_read_at > datetime.now(UTC) + timedelta(minutes=4)
        await dest.replay(item.id, failed.id)
    sender.return_value = Result("SUCCESS")
    assert await worker._work(item.id, lab.factory)
    assert json.loads(sender.await_args.args[1])["replay"] and sender.await_args.args[3] == failed.event_id
    assert not await worker._work(item.id, lab.factory)  # Recheck the unchanged value without a duplicate.
    assert sender.await_count == 2
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        assert (await dest.get(item.id)).next_read_at < datetime.now(UTC) + timedelta(seconds=2)
        await dest.test(item.id)
        regular = (await dest.get(item.id)).next_read_at
    await worker._work(item.id, lab.factory)
    async with lab.factory.begin() as session:
        assert (await owner(session, lab).get(item.id)).next_read_at == regular


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "minutes"), [(400, 0), (422, 0), (403, 60)])
async def test_payload_error_and_longer_cadence_keep_their_schedule(lab, monkeypatch, status, minutes):
    item = await output_for(lab, "normal")
    read = AsyncMock(return_value=[state(lab, 14)])
    sender = AsyncMock(return_value=Result("FAILED", "HTTP_REJECTED", status))
    monkeypatch.setattr(worker, "read_points", read)
    monkeypatch.setattr(worker, "deliver", sender)
    if minutes:
        async with lab.factory.begin() as session:
            await session.execute(text("UPDATE integration_outputs SET interval_ms=3600000 WHERE id=:id"), {"id": item.id})
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        failure = await dest.get(item.id)
        expected = timedelta(minutes=minutes) if minutes else timedelta(seconds=1)
        assert abs(failure.next_read_at - failure.last_live_failure_at - expected) < timedelta(seconds=1)
        await dest.test(item.id)
    sender.return_value = Result("SUCCESS")
    await worker._work(item.id, lab.factory)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        assert (await dest.get(item.id)).next_read_at == failure.next_read_at
        paused = await dest.set_state(item.id, OutputState(state="PAUSED", revision=item.revision))
        assert paused.next_read_at is None
        active = await dest.set_state(item.id, OutputState(state="ACTIVE", revision=paused.revision))
        assert active.next_read_at <= datetime.now(UTC)


@pytest.mark.asyncio
async def test_report_configuration_failure_and_probe_never_advance_sampling(lab, monkeypatch):
    _, item = await report_job(lab, monkeypatch, notify=True)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        row = await dest.lock(item.id)
        assert item.next_read_at is None
        await service.enqueue(session, row, {})
        first = await worker._claim(session, row)
        await worker._finish(session, first, Result("FAILED", "HTTP_REJECTED", 403))
        await dest.test(item.id)
        probe = await worker._claim(session, row)
        await worker._finish(session, probe, Result("SUCCESS"))
        assert (await dest.lock(item.id))["next_read_at"] == row["next_read_at"]
        assert (await dest.get(item.id)).next_read_at is None


@pytest.mark.asyncio
async def test_revoke_keeps_terminal_failure_searchable_but_cancels_retries(monkeypatch, lab):
    item = await output_for(lab, "failed-route")
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[state(lab, 10)]))
    sender = AsyncMock(side_effect=[Result("FAILED", "HTTP_REJECTED", 403), Result("RETRY", "HTTP_RETRY", 503)])
    monkeypatch.setattr(worker, "deliver", sender)
    await tick(lab, item.id)
    await tick(lab, item.id)
    async with lab.factory.begin() as session:
        dest = owner(session, lab)
        before = await dest.get(item.id)
        assert before.live_pending == before.live_failed == 1
        await session.execute(text("""
            UPDATE integration_deliveries SET updated_at=now()-interval '2 hours'
            WHERE output_id=:oid AND status='FAILED'
        """), {"oid": item.id})
        failed, = (await dest.deliveries(item.id, limit=1, after=None, status="FAILED"))[0]
        assert failed.body_retained
        revoked = await dest.set_state(item.id, OutputState(state="REVOKED", revision=item.revision))
        assert revoked.pending == revoked.live_pending == 0
        assert revoked.failed == revoked.live_failed == 1
        assert revoked.last_live_failure_at == failed.updated_at
        for trace in (failed.id, failed.event_id):
            match, = (await dest.deliveries(item.id, limit=1, after=None, status="FAILED", trace_id=trace))[0]
            assert match.id == failed.id and match.last_error == "HTTP_REJECTED"
            assert match.updated_at == failed.updated_at and not match.body_retained
            assert match.next_attempt_at is None and match.attempt_history[0].http_status == 403
        cancelled, = (await dest.deliveries(item.id, limit=1, after=None, status="CANCELLED"))[0]
        assert cancelled.last_error == "STATE_CHANGED" and cancelled.next_attempt_at is None
        assert not cancelled.body_retained and cancelled.attempt_history[0].status == "RETRY"
        with pytest.raises(AppError):
            await dest.replay(item.id, failed.id)
        with pytest.raises(AppError):
            await dest.test(item.id)
    await tick(lab, item.id, retry=True)
    assert sender.await_count == 2
