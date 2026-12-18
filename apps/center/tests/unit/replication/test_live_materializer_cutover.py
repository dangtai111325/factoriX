"""Exact unit tests for Center materializer legacy Latest suppression after WSS_V1 activation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery
from factorix.application.replication.catalog_export import canonical_hash

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)


class _TDResult:
    def __init__(self, succeeded_ids=(), failures=()):
        self.succeeded_ids = list(succeeded_ids)
        self.failures = list(failures)


class _TDClient:
    def __init__(self, log, result=None, error=None):
        self.log = log
        self.result = result or _TDResult()
        self.error = error

    async def write_replica_records(self, tenant_id, items):
        self.log.append(
            {
                "kind": "td_write",
                "tid": tenant_id,
                "items": items,
                "peer_lock_already": any("live_transport" in event.get("sql", "") for event in self.log),
                "latest_write_already": any("INSERT INTO replica_latest" in event.get("sql", "") for event in self.log),
            }
        )
        if self.error is not None:
            raise self.error
        return self.result


class _FakeSession:
    def __init__(self, log):
        self.log = log

    async def execute(self, statement, params=None):
        sql = str(getattr(statement, "text", statement))
        self.log.append({"kind": "session_execute", "sql": sql, "params": params})
        return None


def _inbox_row(scope, *, stream_kind, event_key, source_id, seq=1, event_time=None, value=1.0, quality="GOOD"):
    tid, oiid, otid = scope
    payload = {
        "protocol_version": 1,
        "event_time": (event_time or NOW).isoformat(),
        "quality": quality,
        "value": value,
        "data_type": "float64",
    }
    return {
        "id": uuid4(),
        "tenant_id": tid,
        "origin_installation_id": oiid,
        "origin_tenant_id": otid,
        "stream_kind": stream_kind,
        "stream_generation": uuid4(),
        "seq": seq,
        "source_kind": "signal",
        "origin_source_id": source_id,
        "source_epoch": 1,
        "policy_revision": 1,
        "payload_json": payload,
        "event_key": event_key,
        "content_hash": canonical_hash(payload),
        "state": "RECEIVED",
        "received_at": NOW,
    }


class _Harness:
    def __init__(self, rows, mappings, peer_transports, *, old_latest=None):
        self.rows = rows
        self.mappings = mappings
        self.peer_transports = peer_transports
        self.old_latest = old_latest or {}
        self.log = []

    async def fetch_all(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "fetch_all", "sql": text, "params": params})
        if "ROW_NUMBER()" in text:
            return list(self.rows)
        if "state = 'WAITING_METADATA'" in text:
            return []
        if "LEFT JOIN replica_identity_map" in text:
            return [
                {
                    "tid": tid,
                    "oiid": oiid,
                    "otid": otid,
                    "source_kind": kind,
                    "oid": oid,
                    "center_id": self.mappings.get((tid, oiid, otid, kind, oid)),
                }
                for tid, oiid, otid, kind, oid in zip(
                    params["tids"], params["oiids"], params["otids"], params["kinds"], params["oids"], strict=True
                )
            ]
        if "LEFT JOIN replica_latest" in text:
            out = []
            for tid, mid, rep in zip(params["tids"], params["mids"], params["reps"], strict=True):
                old = self.old_latest.get((tid, mid, rep))
                out.append(
                    {
                        "tid": tid,
                        "mid": mid,
                        "rep": rep,
                        "origin_epoch": old["origin_epoch"] if old else None,
                        "event_time": old["event_time"] if old else None,
                        "ordering_key": old["ordering_key"] if old else None,
                    }
                )
            return out
        if "peer_trust" in text and "live_transport" in text:
            out = []
            for tid, oiid, otid in zip(params["tids"], params["oiids"], params["otids"], strict=True):
                scope = (tid, oiid, otid)
                if scope in self.peer_transports:
                    out.append(
                        {
                            "tid": tid,
                            "oiid": oiid,
                            "otid": otid,
                            "peer_trust_id": uuid4(),
                            "live_transport": self.peer_transports[scope],
                        }
                    )
            return out
        return []

    async def fetch_one(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "fetch_one", "sql": text, "params": params})
        if "FROM replica_origin_epochs" in text:
            return {"current_epoch": 1}
        return None

    async def execute(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "execute", "sql": text, "params": params})
        return None


def _install(monkeypatch, harness, *, td_dsn="configured"):
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(tdengine_dsn=td_dsn))
    monkeypatch.setattr(delivery, "_is_postgres", lambda _session: True)
    monkeypatch.setattr(delivery, "fetch_all", harness.fetch_all)
    monkeypatch.setattr(delivery, "fetch_one", harness.fetch_one)
    monkeypatch.setattr(delivery, "execute", harness.execute)
    return _FakeSession(harness.log)


def _event_index(log, predicate):
    return next(index for index, event in enumerate(log) if predicate(event))


@pytest.mark.asyncio
async def test_wss_v1_suppresses_legacy_latest_but_materializes_history(monkeypatch):
    tenant = uuid4()
    wss_scope = (tenant, uuid4(), uuid4())
    legacy_scope = (tenant, uuid4(), uuid4())
    w_live_source, w_live_mapped = uuid4(), uuid4()
    w_hist_source, w_hist_mapped = uuid4(), uuid4()
    l_live_source, l_live_mapped = uuid4(), uuid4()
    wss_live = _inbox_row(wss_scope, stream_kind="latest_signal", event_key="wss-live", source_id=w_live_source, seq=2)
    wss_hist = _inbox_row(
        wss_scope,
        stream_kind="signal_operational",
        event_key="wss-hist",
        source_id=w_hist_source,
        seq=3,
        event_time=NOW - timedelta(seconds=5),
        value=12.5,
    )
    legacy_live = _inbox_row(
        legacy_scope, stream_kind="latest_signal", event_key="legacy-live", source_id=l_live_source, seq=4, value=20.0
    )
    mappings = {
        (*wss_scope, "signal", w_live_source): w_live_mapped,
        (*wss_scope, "signal", w_hist_source): w_hist_mapped,
        (*legacy_scope, "signal", l_live_source): l_live_mapped,
    }
    old_latest = {
        (tenant, w_live_mapped, "signal"): {
            "origin_epoch": 1,
            "event_time": NOW - timedelta(days=1),
            "ordering_key": delivery._replica_order_key(1, NOW - timedelta(days=1), 1),
        },
        (tenant, w_hist_mapped, "signal"): {
            "origin_epoch": 1,
            "event_time": NOW - timedelta(days=1),
            "ordering_key": delivery._replica_order_key(1, NOW - timedelta(days=1), 1),
        },
        (tenant, l_live_mapped, "signal"): {
            "origin_epoch": 1,
            "event_time": NOW - timedelta(days=1),
            "ordering_key": delivery._replica_order_key(1, NOW - timedelta(days=1), 1),
        },
    }
    harness = _Harness(
        [wss_live, wss_hist, legacy_live],
        mappings,
        {wss_scope: "WSS_V1", legacy_scope: "LEGACY"},
        old_latest=old_latest,
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(wss_hist["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 2, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    expected_scopes = sorted([wss_scope, legacy_scope], key=lambda s: (str(s[0]), str(s[1]), str(s[2])))
    peer_queries = [event for event in harness.log if event["kind"] == "fetch_all" and "live_transport" in event["sql"]]
    assert len(peer_queries) == 1
    peer_query = peer_queries[0]
    assert "FOR UPDATE OF pt" in peer_query["sql"]
    assert "ORDER BY pt.id" in peer_query["sql"]
    assert "COALESCE(pt.live_transport, 'LEGACY')" in peer_query["sql"]
    assert peer_query["params"]["tids"] == [scope[0] for scope in expected_scopes]
    assert peer_query["params"]["oiids"] == [scope[1] for scope in expected_scopes]
    assert peer_query["params"]["otids"] == [scope[2] for scope in expected_scopes]

    td_event = next(event for event in harness.log if event["kind"] == "td_write")
    assert td_event["peer_lock_already"] is False
    assert td_event["latest_write_already"] is False
    td_index = _event_index(harness.log, lambda event: event["kind"] == "td_write")
    peer_lock_index = _event_index(harness.log, lambda event: event is peer_query)
    assert td_index < peer_lock_index

    latest_batches = [
        event for event in harness.log
        if event["kind"] == "session_execute" and "INSERT INTO replica_latest" in event["sql"]
    ]
    assert len(latest_batches) == 1
    latest_params = latest_batches[0]["params"]
    assert {params["msid"] for params in latest_params} == {l_live_mapped}
    assert peer_lock_index < _event_index(harness.log, lambda event: event is latest_batches[0])

    history_inserts = [
        event for event in harness.log
        if event["kind"] == "execute" and "INSERT INTO replica_history_records" in event["sql"]
    ]
    assert len(history_inserts) == 1
    assert history_inserts[0]["params"]["msid"] == w_hist_mapped
    assert history_inserts[0]["params"]["ek"] == "wss-hist"
    assert peer_lock_index < _event_index(harness.log, lambda event: event is history_inserts[0])

    suppressed_updates = [
        event for event in harness.log
        if event["kind"] == "execute" and "LEGACY_LATEST_SUPPRESSED" in event["sql"]
    ]
    assert len(suppressed_updates) == 1
    assert "state='POLICY_EXCLUDED'" in suppressed_updates[0]["sql"]
    assert suppressed_updates[0]["params"]["ids"] == [wss_live["id"]]
    assert peer_lock_index < _event_index(harness.log, lambda event: event is suppressed_updates[0])

    applied_batches = [
        event for event in harness.log
        if event["kind"] == "execute"
        and "UPDATE replication_inbox" in event["sql"]
        and "state='APPLIED'" in event["sql"]
    ]
    assert len(applied_batches) == 1
    assert applied_batches[0]["params"]["ids"] == [legacy_live["id"]]
    assert all(wss_live["id"] not in event["params"].get("ids", []) for event in applied_batches)

    history_applied = [
        event for event in harness.log
        if event["kind"] == "execute"
        and "UPDATE replication_inbox" in event["sql"]
        and "state = 'APPLIED'" in event["sql"]
        and event["params"].get("id") == wss_hist["id"]
    ]
    assert len(history_applied) == 1

    checkpoint_updates = [
        event for event in harness.log
        if event["kind"] == "execute" and "UPDATE replication_checkpoints" in event["sql"]
    ]
    assert {event["params"]["skind"] for event in checkpoint_updates} == {"latest_signal", "signal_operational"}
    assert all(event["params"].get("sgen") != wss_live["stream_generation"] for event in checkpoint_updates)

    # Suppressed legacy Latest events never feed recording or v2 notifications.
    recording_queries = [
        event for event in harness.log
        if event["kind"] == "fetch_all" and "AS k(id)" in event["sql"] and "storage_bindings" in event["sql"]
    ]
    notify_queries = [
        event for event in harness.log
        if event["kind"] == "fetch_all" and "FROM replica_signals rs JOIN fleet_installations fi" in event["sql"]
    ]
    assert len(recording_queries) == 1 and recording_queries[0]["params"]["ids"] == [l_live_mapped]
    assert len(notify_queries) == 1 and notify_queries[0]["params"]["ids"] == [l_live_mapped]
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
async def test_wss_v1_latest_only_is_policy_excluded_not_faked_or_purged(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source_id, mapped_id = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="latest_signal", event_key="wss-only", source_id=source_id)
    harness = _Harness(
        [row],
        {(*scope, "signal", source_id): mapped_id},
        {scope: "WSS_V1"},
        old_latest={
            (scope[0], mapped_id, "signal"): {
                "origin_epoch": 1,
                "event_time": NOW - timedelta(days=1),
                "ordering_key": delivery._replica_order_key(1, NOW - timedelta(days=1), 1),
            }
        },
    )
    session = _install(monkeypatch, harness)

    result = await delivery.run_center_materializer_cycle(session)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    suppressed = [event for event in harness.log if "POLICY_EXCLUDED" in event.get("sql", "")]
    assert len(suppressed) == 1 and suppressed[0]["params"]["ids"] == [row["id"]]
    assert "LEGACY_LATEST_SUPPRESSED" in suppressed[0]["sql"]
    assert not any("FENCED" in event.get("sql", "") or "QUARANTINED" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_checkpoints" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
async def test_wss_v1_history_td_failure_is_not_acked_or_purged(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source_id, mapped_id = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="signal_operational", event_key="wss-td-fail", source_id=source_id, value=7.5)
    harness = _Harness([row], {(*scope, "signal", source_id): mapped_id}, {scope: "WSS_V1"})
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, error=ConnectionError("TDengine unavailable"))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result["applied"] == 0 and result["td_failed"] == 1
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_inbox" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_checkpoints" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_value,peer_missing", [(None, True), ("", False), ("LEGACY", False), ("legacy", False)])
async def test_default_legacy_transport_preserves_existing_materialization(monkeypatch, transport_value, peer_missing):
    scope = (uuid4(), uuid4(), uuid4())
    live_source, live_mapped = uuid4(), uuid4()
    hist_source, hist_mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="legacy-live-ok", source_id=live_source, seq=1, value=1.5)
    hist = _inbox_row(
        scope,
        stream_kind="signal_operational",
        event_key="legacy-hist-ok",
        source_id=hist_source,
        seq=2,
        event_time=NOW - timedelta(hours=1),
        value=2.5,
    )
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", live_source): live_mapped, (*scope, "signal", hist_source): hist_mapped},
        {} if peer_missing else {scope: transport_value},
    )
    session = _install(monkeypatch, harness, td_dsn="")

    result = await delivery.run_center_materializer_cycle(session)

    assert result["applied"] == 2 and result["td_failed"] == 0
    latest_batches = [
        event for event in harness.log
        if event["kind"] == "session_execute" and "INSERT INTO replica_latest" in event["sql"]
    ]
    assert len(latest_batches) == 1
    assert {params["msid"] for params in latest_batches[0]["params"]} == {live_mapped, hist_mapped}
    assert any(
        event["kind"] == "execute"
        and "UPDATE replication_inbox" in event["sql"]
        and "state='APPLIED'" in event["sql"]
        and event["params"]["ids"] == [live["id"]]
        for event in harness.log
    )
    assert any(
        event["kind"] == "execute"
        and "UPDATE replication_inbox" in event["sql"]
        and "state = 'APPLIED'" in event["sql"]
        and event["params"].get("id") == hist["id"]
        for event in harness.log
    )
    assert not any("LEGACY_LATEST_SUPPRESSED" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
async def test_materializer_peer_lock_preserves_live_apply_canonical_evidence(monkeypatch):
    """A canonical replica_latest row written by live_apply.py is never overwritten by delayed legacy rows."""
    scope = (uuid4(), uuid4(), uuid4())
    source_id, mapped_id = uuid4(), uuid4()
    legacy_latest = _inbox_row(
        scope, stream_kind="latest_signal", event_key="delayed-legacy", source_id=source_id, seq=9, value=44.0
    )
    live_ordering_key = json.dumps([1, NOW.isoformat(), 1, "live-event-a"])
    harness = _Harness(
        [legacy_latest],
        {(*scope, "signal", source_id): mapped_id},
        {scope: "WSS_V1"},
        old_latest={
            (scope[0], mapped_id, "signal"): {
                "origin_epoch": 1,
                "event_time": NOW - timedelta(minutes=1),
                "ordering_key": live_ordering_key,
            }
        },
    )
    session = _install(monkeypatch, harness)

    result = await delivery.run_center_materializer_cycle(session)

    assert result["applied"] == 0
    peer_lock_index = _event_index(
        harness.log, lambda event: event["kind"] == "fetch_all" and "FOR UPDATE OF pt" in event["sql"]
    )
    assert peer_lock_index < len(harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert any(
        event["kind"] == "execute"
        and "POLICY_EXCLUDED" in event["sql"]
        and event["params"]["ids"] == [legacy_latest["id"]]
        for event in harness.log
    )
