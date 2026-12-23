"""Exact unit tests for Center materializer legacy Latest suppression after WSS_V1 activation."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery, peer_lock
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
                "peer_lock_already": any("FOR UPDATE OF pt" in event.get("sql", "") for event in self.log),
                "advisory_lock_already": any("pg_advisory_xact_lock" in event.get("sql", "") for event in self.log),
                "latest_write_already": any("INSERT INTO replica_latest" in event.get("sql", "") for event in self.log),
            }
        )
        if self.error is not None:
            raise self.error
        return self.result


class _BlockingTDClient(_TDClient):
    def __init__(self, log, result, entered, release):
        super().__init__(log, result)
        self.entered = entered
        self.release = release

    async def write_replica_records(self, tenant_id, items):
        self.entered.set()
        await self.release.wait()
        return await super().write_replica_records(tenant_id, items)


class _PeerLockManager:
    def __init__(self):
        self.locks = {}
        self.session_keys = {}
        self.order = []

    def _lock(self, key):
        return self.locks.setdefault(key, asyncio.Lock())

    async def lock(self, session, *, tenant_id, origin_installation_id):
        key = peer_lock.replica_peer_lock_scope(tenant_id, origin_installation_id)
        await self._lock(key).acquire()
        self.session_keys[id(session)] = key
        self.order.append(("acquired", key))

    async def acquire_key(self, key):
        await self._lock(key).acquire()
        self.order.append(("mutation_acquired", key))

    def release_for_session(self, session):
        key = self.session_keys.pop(id(session), None)
        if key is not None:
            self._lock(key).release()
            self.order.append(("released", key))

    def release_key(self, key):
        self._lock(key).release()
        self.order.append(("mutation_released", key))


def _peer_row(scope, transport="LEGACY", *, state="ACTIVE", peer_revoked=False, fleet_revoked=False, expired=False, export_scope=None):
    tid, oiid, otid = scope
    return {
        "peer_trust_id": uuid4(),
        "live_transport": transport,
        "peer_state": state,
        "peer_revoked": peer_revoked,
        "fleet_revoked": fleet_revoked,
        "expired": expired,
        "export_scope_json": export_scope if export_scope is not None else {"mode": "ALL"},
    }


class _FakeSession:
    def __init__(self, log):
        self.log = log

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, statement, params=None):
        sql = str(getattr(statement, "text", statement))
        self.log.append({"kind": "session_execute", "sql": sql, "params": params})
        return None

    async def commit(self):
        self.log.append({"kind": "commit"})
        return None


class _RaceSession(_FakeSession):
    def __init__(self, log, manager):
        super().__init__(log)
        self.manager = manager

    async def commit(self):
        await super().commit()
        self.manager.release_for_session(self)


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
    def __init__(self, rows, mappings, peer_transports, *, old_latest=None, drop_on_re_read=False,
                 policies=None, catalog=None, resources=None, latest_conflicts=None):
        self.rows = rows
        self.mappings = mappings
        self.peer_transports = peer_transports
        self.old_latest = old_latest or {}
        self.drop_on_re_read = drop_on_re_read
        self.policies = policies or {}
        self.catalog = catalog or {}
        self.resources = list(resources or [])
        self.latest_conflicts = set(latest_conflicts or ())
        self.log = []

    async def fetch_all(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "fetch_all", "sql": text, "params": params})
        if "FROM replication_inbox" in text and "id = ANY" in text:
            if self.drop_on_re_read:
                return []
            ids = set(params["ids"])
            return [
                row for row in self.rows
                if row["id"] in ids and row.get("state") == "RECEIVED"
            ]
        if "ROW_NUMBER()" in text:
            return list(self.rows)
        if "state = 'WAITING_METADATA'" in text:
            return []
        if "LEFT JOIN replica_identity_map" in text:
            out = []
            for tid, oiid, otid, kind, oid in zip(
                params["tids"], params["oiids"], params["otids"], params["kinds"], params["oids"], strict=True
            ):
                center_id = self.mappings.get((tid, oiid, otid, kind, oid))
                if center_id is None:
                    out.append({
                        "tid": tid, "oiid": oiid, "otid": otid, "source_kind": kind, "oid": oid,
                        "center_id": None, "accessible": None, "status": None, "mapped_resource_id": None,
                        "project_exists": False, "retired": False,
                    })
                    continue
                meta = {
                    "tid": tid, "oiid": oiid, "otid": otid, "source_kind": kind, "oid": oid,
                    "center_id": center_id, "accessible": True, "status": "ACTIVE",
                    "mapped_resource_id": None, "project_exists": True, "retired": False,
                }
                meta.update(self.catalog.get((tid, oiid, otid, kind, oid), {}))
                out.append(meta)
            return out
        if "IS DISTINCT FROM k.exp_oiid" in text:
            return [
                {"tid": tid, "mid": mid, "rep": rep}
                for tid, mid, rep in zip(params["tids"], params["mids"], params["reps"], strict=True)
                if (tid, mid, rep) in self.latest_conflicts
            ]
        if "LEFT JOIN replica_latest" in text:
            out = []
            for tid, mid, rep in zip(params["tids"], params["mids"], params["reps"], strict=True):
                old = self.old_latest.get((tid, mid, rep))
                origin_iid = old.get("origin_installation_id") if old else None
                origin_tid = old.get("origin_tenant_id") if old else None
                if old is not None and (origin_iid is None or origin_tid is None):
                    for (m_tid, m_oiid, m_otid, m_kind, _oid), m_mid in self.mappings.items():
                        if m_tid == tid and m_mid == mid and m_kind == rep:
                            origin_iid = origin_iid or m_oiid
                            origin_tid = origin_tid or m_otid
                            break
                out.append(
                    {
                        "tid": tid,
                        "mid": mid,
                        "rep": rep,
                        "origin_installation_id": origin_iid,
                        "origin_tenant_id": origin_tid,
                        "origin_epoch": old["origin_epoch"] if old else None,
                        "event_time": old["event_time"] if old else None,
                        "ordering_key": old["ordering_key"] if old else None,
                    }
                )
            return out
        if "FROM replica_resources" in text:
            return list(self.resources)
        if "peer_trust" in text and "live_transport" in text:
            out = []
            for tid, oiid, otid in zip(params["tids"], params["oiids"], params["otids"], strict=True):
                scope = (tid, oiid, otid)
                raw = self.peer_transports.get(scope, [])
                if isinstance(raw, str):
                    raw = [_peer_row(scope, raw)]
                elif isinstance(raw, dict):
                    raw = [raw]
                for binding in raw or []:
                    if isinstance(binding, str):
                        binding = _peer_row(scope, binding)
                    if binding.get("fleet_revoked"):
                        continue
                    if binding.get("peer_state", "ACTIVE") not in {"ACTIVE", "ROTATING"}:
                        continue
                    if binding.get("peer_revoked") or binding.get("expired"):
                        continue
                    out.append(
                        {
                            "tid": tid,
                            "oiid": oiid,
                            "otid": otid,
                            "peer_trust_id": binding["peer_trust_id"],
                            "live_transport": binding["live_transport"],
                            "export_scope_json": binding.get("export_scope_json") or {"mode": "ALL"},
                        }
                    )
            out.sort(key=lambda row: str(row["peer_trust_id"]))
            return out
        return []

    async def fetch_one(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "fetch_one", "sql": text, "params": params})
        if "FROM replica_origin_epochs" in text:
            return {"current_epoch": 1}
        if "FROM sync_policies" in text:
            return self.policies.get((params["tid"], params["oid"]))
        return None

    async def execute(self, _session, sql, params):
        text = str(sql)
        self.log.append({"kind": "execute", "sql": text, "params": params})
        return None


def _install(monkeypatch, harness, *, td_dsn="configured", manager=None, session=None):
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(tdengine_dsn=td_dsn))
    monkeypatch.setattr(delivery, "_is_postgres", lambda _session: True)
    monkeypatch.setattr(delivery, "fetch_all", harness.fetch_all)
    monkeypatch.setattr(delivery, "fetch_one", harness.fetch_one)
    monkeypatch.setattr(delivery, "execute", harness.execute)
    if manager is not None:
        monkeypatch.setattr(delivery, "lock_replica_peer", manager.lock)
        return _RaceSession(harness.log, manager)
    return session if session is not None else _FakeSession(harness.log)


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
    peer_queries = [event for event in harness.log if event["kind"] == "fetch_all" and "live_transport" in event["sql"]]
    assert len(peer_queries) == 4
    by_scope = {}
    for query in peer_queries:
        scope = (query["params"]["tids"][0], query["params"]["oiids"][0], query["params"]["otids"][0])
        by_scope.setdefault(scope, []).append(query)
    assert set(by_scope) == {wss_scope, legacy_scope}
    for scope, queries in by_scope.items():
        assert len(queries) == 2
        precheck_query, peer_query = queries
        assert "FOR UPDATE OF pt" not in precheck_query["sql"]
        assert "FOR UPDATE OF pt" in peer_query["sql"]
        fleet_locks = [
            event for event in harness.log
            if event["kind"] == "session_execute" and "FOR NO KEY UPDATE" in event["sql"]
            and event["params"] == {"tid": scope[0], "oiid": scope[1]}
        ]
        assert len(fleet_locks) == 1
        assert harness.log.index(precheck_query) < harness.log.index(fleet_locks[0]) < harness.log.index(peer_query)
        for query in queries:
            assert "ORDER BY pt.id" in query["sql"]
            assert "pt.state IN ('ACTIVE', 'ROTATING')" in query["sql"]
            assert "pt.revoked_at IS NULL" in query["sql"]
            assert "(pt.expires_at IS NULL OR pt.expires_at > :now)" in query["sql"]
            assert "fi.enrollment_state <> 'REVOKED'" in query["sql"]
            assert "fi.link_status <> 'REVOKED'" in query["sql"]
            assert "COALESCE(pt.live_transport" not in query["sql"]
            assert query["params"]["tids"] == [scope[0]]
            assert query["params"]["oiids"] == [scope[1]]
            assert query["params"]["otids"] == [scope[2]]

    td_event = next(event for event in harness.log if event["kind"] == "td_write")
    assert td_event["peer_lock_already"] is False
    assert td_event["advisory_lock_already"] is True
    assert td_event["latest_write_already"] is False
    wss_precheck, wss_lock_query = by_scope[wss_scope]
    legacy_precheck, legacy_lock_query = by_scope[legacy_scope]
    wss_lock_advisory = next(
        event for event in harness.log
        if event["kind"] == "session_execute" and "hashtextextended" in event["sql"]
        and str(wss_scope[1]) in event["params"]["scope"]
    )
    legacy_lock_advisory = next(
        event for event in harness.log
        if event["kind"] == "session_execute" and "hashtextextended" in event["sql"]
        and str(legacy_scope[1]) in event["params"]["scope"]
    )
    wss_lock_index = _event_index(harness.log, lambda event: event is wss_lock_query)
    legacy_lock_index = _event_index(harness.log, lambda event: event is legacy_lock_query)
    td_index = _event_index(harness.log, lambda event: event is td_event)
    assert _event_index(harness.log, lambda event: event is wss_lock_advisory) < _event_index(
        harness.log, lambda event: event is wss_precheck
    ) < td_index < wss_lock_index
    commit_indices = [index for index, event in enumerate(harness.log) if event["kind"] == "commit"]
    assert len(commit_indices) == 2
    assert _event_index(harness.log, lambda event: event is wss_lock_query) < commit_indices[0]
    assert commit_indices[0] < _event_index(harness.log, lambda event: event is legacy_lock_advisory) < legacy_lock_index
    assert legacy_lock_index < commit_indices[1]
    assert not any("74200403" in event.get("sql", "") for event in harness.log)

    latest_batches = [
        event for event in harness.log
        if event["kind"] == "session_execute" and "INSERT INTO replica_latest" in event["sql"]
    ]
    assert len(latest_batches) == 1
    latest_params = latest_batches[0]["params"]
    assert {params["msid"] for params in latest_params} == {l_live_mapped}
    assert legacy_lock_index < _event_index(harness.log, lambda event: event is latest_batches[0])

    history_inserts = [
        event for event in harness.log
        if event["kind"] == "execute" and "INSERT INTO replica_history_records" in event["sql"]
    ]
    assert len(history_inserts) == 1
    assert history_inserts[0]["params"]["msid"] == w_hist_mapped
    assert history_inserts[0]["params"]["ek"] == "wss-hist"
    assert wss_lock_index < _event_index(harness.log, lambda event: event is history_inserts[0])

    suppressed_updates = [
        event for event in harness.log
        if event["kind"] == "execute" and "LEGACY_LATEST_SUPPRESSED" in event["sql"]
    ]
    assert len(suppressed_updates) == 1
    assert "state='POLICY_EXCLUDED'" in suppressed_updates[0]["sql"]
    assert suppressed_updates[0]["params"]["ids"] == [wss_live["id"]]
    assert wss_lock_index < _event_index(harness.log, lambda event: event is suppressed_updates[0])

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
async def test_default_legacy_transport_preserves_existing_materialization(monkeypatch):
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
        {scope: "LEGACY"},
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
    assert not any("PEER_TRANSPORT_UNAUTHORIZED" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "peer_fixture",
    [
        "missing",
        "revoked",
        "disconnected",
        "expired",
        "fleet_revoked",
        "ambiguous_transports",
        "invalid_transport",
        "blank_transport",
    ],
)
async def test_unresolved_replica_peer_fails_closed_without_writes_or_false_ack(monkeypatch, peer_fixture):
    scope = (uuid4(), uuid4(), uuid4())
    live_source, live_mapped = uuid4(), uuid4()
    hist_source, hist_mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="denied-live", source_id=live_source, seq=1, value=3.5)
    hist = _inbox_row(
        scope,
        stream_kind="signal_operational",
        event_key="denied-hist",
        source_id=hist_source,
        seq=2,
        event_time=NOW - timedelta(hours=1),
        value=4.5,
    )
    if peer_fixture == "missing":
        peers = {}
    elif peer_fixture == "revoked":
        peers = {scope: [_peer_row(scope, "LEGACY", state="REVOKED", peer_revoked=True)]}
    elif peer_fixture == "disconnected":
        peers = {scope: [_peer_row(scope, "LEGACY", state="DISCONNECTED", peer_revoked=True)]}
    elif peer_fixture == "expired":
        peers = {scope: [_peer_row(scope, "LEGACY", state="ROTATING", expired=True)]}
    elif peer_fixture == "fleet_revoked":
        peers = {scope: [_peer_row(scope, "LEGACY", fleet_revoked=True)]}
    elif peer_fixture == "ambiguous_transports":
        peers = {scope: [_peer_row(scope, "LEGACY"), _peer_row(scope, "WSS_V1")]}
    elif peer_fixture == "invalid_transport":
        peers = {scope: [_peer_row(scope, "legacy")]}
    else:
        peers = {scope: [_peer_row(scope, "")]}
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", live_source): live_mapped, (*scope, "signal", hist_source): hist_mapped},
        peers,
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(hist["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_source_capabilities" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("FENCED" in event.get("sql", "") or "QUARANTINED" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_checkpoints" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE fleet_installations" in event.get("sql", "") for event in harness.log)
    assert not any("storage_bindings" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)
    unauthorized = [
        event for event in harness.log
        if event["kind"] == "execute" and "PEER_TRANSPORT_UNAUTHORIZED" in event["sql"]
    ]
    assert len(unauthorized) == 1
    assert "state='POLICY_EXCLUDED'" in unauthorized[0]["sql"]
    assert "applied_at=NULL" in unauthorized[0]["sql"]
    assert set(unauthorized[0]["params"]["ids"]) == {live["id"], hist["id"]}
    lock_query = next(
        event for event in harness.log
        if event["kind"] == "fetch_all" and "live_transport" in event["sql"] and "FOR UPDATE OF pt" in event["sql"]
    )
    assert _event_index(harness.log, lambda event: event is lock_query) < _event_index(
        harness.log, lambda event: event is unauthorized[0]
    )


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


@pytest.mark.asyncio
async def test_materializer_bounded_re_read_skips_rows_already_materialized(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source_id, mapped_id = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="signal_operational", event_key="stale-selected", source_id=source_id)
    harness = _Harness(
        [row],
        {(*scope, "signal", source_id): mapped_id},
        {scope: "LEGACY"},
        drop_on_re_read=True,
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(row["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)
    re_read = [
        event for event in harness.log
        if event["kind"] == "fetch_all" and "FROM replication_inbox" in event["sql"] and "id = ANY" in event["sql"]
    ]
    assert len(re_read) == 1
    assert "LIMIT 1000" in re_read[0]["sql"]
    assert "FOR UPDATE" in re_read[0]["sql"]
    assert re_read[0]["params"] == {
        "tid": scope[0],
        "oiid": scope[1],
        "ids": [row["id"]],
        "now": re_read[0]["params"]["now"],
    }
    lock_event = next(
        event for event in harness.log
        if event["kind"] == "session_execute" and "hashtextextended" in event["sql"]
    )
    assert str(scope[1]) in lock_event["params"]["scope"]
    assert _event_index(harness.log, lambda event: event is lock_event) < _event_index(
        harness.log, lambda event: event is re_read[0]
    )
    commit_index = _event_index(harness.log, lambda event: event["kind"] == "commit")
    assert _event_index(harness.log, lambda event: event is re_read[0]) < commit_index


@pytest.mark.asyncio
async def test_materializer_holds_peer_lock_across_tdengine_until_commit(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source_id, mapped_id = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="signal_operational", event_key="race-materializer-first", source_id=source_id)
    harness = _Harness([row], {(*scope, "signal", source_id): mapped_id}, {scope: "LEGACY"})
    manager = _PeerLockManager()
    session = _install(monkeypatch, harness, manager=manager)
    entered, release_td = asyncio.Event(), asyncio.Event()
    td_client = _BlockingTDClient(
        harness.log,
        _TDResult(succeeded_ids=[str(row["id"])]),
        entered,
        release_td,
    )
    key = peer_lock.replica_peer_lock_scope(scope[0], scope[1])
    materializer = asyncio.create_task(delivery.run_center_materializer_cycle(session, td_client=td_client))
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    mutation_done = asyncio.Event()

    async def revoke_waiting_for_peer_lock():
        await manager.acquire_key(key)
        manager.order.append(("mutation_committed", key))
        manager.release_key(key)
        mutation_done.set()

    mutation = asyncio.create_task(revoke_waiting_for_peer_lock())
    await asyncio.sleep(0)
    assert not mutation_done.is_set()
    release_td.set()
    result = await asyncio.wait_for(materializer, timeout=2.0)
    await asyncio.wait_for(mutation, timeout=2.0)

    assert result["applied"] == 1
    acquired = manager.order.index(("acquired", key))
    released = manager.order.index(("released", key))
    mutation_acquired = manager.order.index(("mutation_acquired", key))
    assert acquired < released < mutation_acquired
    assert any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)


@pytest.mark.asyncio
async def test_revoke_wins_peer_lock_before_tdengine_and_preserves_rows(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    live_source, live_mapped = uuid4(), uuid4()
    hist_source, hist_mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="race-revoke-live", source_id=live_source, seq=1)
    hist = _inbox_row(
        scope,
        stream_kind="signal_operational",
        event_key="race-revoke-hist",
        source_id=hist_source,
        seq=2,
        event_time=NOW - timedelta(minutes=5),
    )
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", live_source): live_mapped, (*scope, "signal", hist_source): hist_mapped},
        {scope: "LEGACY"},
    )
    manager = _PeerLockManager()
    key = peer_lock.replica_peer_lock_scope(scope[0], scope[1])
    await manager.acquire_key(key)
    harness.peer_transports[scope] = [_peer_row(scope, "LEGACY", state="REVOKED", peer_revoked=True)]
    manager.order.append(("mutation_committed", key))
    session = _install(monkeypatch, harness, manager=manager)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(hist["id"])]))

    materializer = asyncio.create_task(delivery.run_center_materializer_cycle(session, td_client=td_client))
    for _ in range(20):
        await asyncio.sleep(0)
        if any(event["kind"] == "fetch_all" and "ROW_NUMBER()" in event["sql"] for event in harness.log):
            break
    await asyncio.sleep(0)
    assert not materializer.done()
    manager.release_key(key)
    result = await asyncio.wait_for(materializer, timeout=2.0)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)
    unauthorized = [
        event for event in harness.log
        if event["kind"] == "execute" and "PEER_TRANSPORT_UNAUTHORIZED" in event["sql"]
    ]
    assert len(unauthorized) == 1
    assert set(unauthorized[0]["params"]["ids"]) == {live["id"], hist["id"]}
    released = manager.order.index(("mutation_released", key))
    acquired = manager.order.index(("acquired", key))
    assert released < acquired


@pytest.mark.asyncio
async def test_policy_update_winning_peer_lock_denies_late_history_and_latest(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    live_source, live_mapped = uuid4(), uuid4()
    hist_source, hist_mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="policy-race-live", source_id=live_source, seq=1)
    hist = _inbox_row(
        scope, stream_kind="signal_operational", event_key="policy-race-hist",
        source_id=hist_source, seq=2, event_time=NOW - timedelta(minutes=1),
    )
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", live_source): live_mapped, (*scope, "signal", hist_source): hist_mapped},
        {scope: "LEGACY"},
    )
    manager = _PeerLockManager()
    key = peer_lock.replica_peer_lock_scope(scope[0], scope[1])
    await manager.acquire_key(key)
    harness.policies[(scope[0], scope[1])] = {
        "default_mode": "LOCAL_ONLY", "rules_json": [], "origin_installation_id": str(scope[1]),
    }
    manager.order.append(("mutation_committed", key))
    session = _install(monkeypatch, harness, manager=manager)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(hist["id"])]))

    materializer = asyncio.create_task(delivery.run_center_materializer_cycle(session, td_client=td_client))
    for _ in range(20):
        await asyncio.sleep(0)
        if any(event["kind"] == "fetch_all" and "ROW_NUMBER()" in event["sql"] for event in harness.log):
            break
    await asyncio.sleep(0)
    assert not materializer.done()
    manager.release_key(key)
    result = await asyncio.wait_for(materializer, timeout=2.0)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_source_capabilities" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_checkpoints" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)
    denied = [
        event for event in harness.log
        if event["kind"] == "execute" and "POLICY_DENIED" in event["sql"]
    ]
    assert len(denied) == 1
    assert "state='POLICY_EXCLUDED'" in denied[0]["sql"] and "applied_at=NULL" in denied[0]["sql"]
    assert set(denied[0]["params"]["ids"]) == {live["id"], hist["id"]}
    assert manager.order.index(("mutation_released", key)) < manager.order.index(("acquired", key))


@pytest.mark.asyncio
async def test_model_snapshot_with_denied_nested_field_is_policy_excluded_before_td(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="model_snapshot", event_key="model-field-denied", source_id=source, seq=1)
    row["source_kind"] = "model"
    row["payload_json"] = {**row["payload_json"], "value": {"temp": 40.0, "secret": 99.0}, "data_type": "json"}
    row["content_hash"] = canonical_hash(row["payload_json"])
    harness = _Harness(
        [row],
        {(*scope, "model", source): mapped},
        {scope: "LEGACY"},
        policies={(scope[0], scope[1]): {
            "default_mode": "LATEST",
            "origin_installation_id": str(scope[1]),
            "rules_json": [
                {"selector_kind": "model", "selector_id": str(source), "mode": "FULL_HISTORY", "history_modes": ["model_snapshot"]},
                {"selector_kind": "field", "selector_id": str(source), "field_path": "secret", "mode": "LOCAL_ONLY"},
            ],
        }},
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(row["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    denied = [event for event in harness.log if event["kind"] == "execute" and "POLICY_DENIED" in event["sql"]]
    assert len(denied) == 1 and denied[0]["params"]["ids"] == [row["id"]]


@pytest.mark.asyncio
async def test_policy_allows_latest_but_excludes_history_before_td_and_ack(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    live_source, live_mapped = uuid4(), uuid4()
    hist_source, hist_mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="policy-latest", source_id=live_source, seq=1)
    hist = _inbox_row(
        scope, stream_kind="signal_operational", event_key="policy-hist",
        source_id=hist_source, seq=2, event_time=NOW - timedelta(minutes=1),
    )
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", live_source): live_mapped, (*scope, "signal", hist_source): hist_mapped},
        {scope: "LEGACY"},
        policies={(scope[0], scope[1]): {
            "default_mode": "LATEST", "rules_json": [], "origin_installation_id": str(scope[1]),
        }},
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(hist["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 1, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    denied = [event for event in harness.log if event["kind"] == "execute" and "POLICY_DENIED" in event["sql"]]
    assert len(denied) == 1 and denied[0]["params"]["ids"] == [hist["id"]]
    applied = [event for event in harness.log if event["kind"] == "execute" and "state='APPLIED'" in event["sql"]]
    assert len(applied) == 1 and applied[0]["params"]["ids"] == [live["id"]]


@pytest.mark.asyncio
async def test_export_scope_denies_out_of_scope_late_rows(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="latest_signal", event_key="scope-denied", source_id=source, seq=1)
    harness = _Harness(
        [row],
        {(*scope, "signal", source): mapped},
        {scope: _peer_row(scope, "LEGACY", export_scope={"mode": "SELECTED", "resource_ids": [str(uuid4())]})},
    )
    session = _install(monkeypatch, harness)

    result = await delivery.run_center_materializer_cycle(session)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") for event in harness.log)
    denied = [event for event in harness.log if event["kind"] == "execute" and "POLICY_DENIED" in event["sql"]]
    assert len(denied) == 1 and denied[0]["params"]["ids"] == [row["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("catalog_state", "expected_state", "expected_reason"),
    [
        ({"project_exists": False, "retired": False}, "WAITING_METADATA", "UNKNOWN_SOURCE_METADATA"),
        ({"project_exists": False, "retired": True}, "POLICY_EXCLUDED", "SOURCE_RETIRED"),
        ({"project_exists": True, "accessible": False, "status": "ARCHIVED"}, "POLICY_EXCLUDED", "SOURCE_RETIRED"),
        ({"project_exists": True, "accessible": True, "status": "PAUSED"}, "POLICY_EXCLUDED", "SOURCE_NOT_AUTHORIZED"),
    ],
)
async def test_catalog_metadata_unknown_and_retired_states_are_distinct(monkeypatch, catalog_state, expected_state, expected_reason):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="signal_operational", event_key="catalog-state", source_id=source, seq=1)
    harness = _Harness(
        [row],
        {(*scope, "signal", source): mapped},
        {scope: "LEGACY"},
        catalog={(*scope, "signal", source): catalog_state},
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(row["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result["applied"] == 0 and result["td_failed"] == 0
    if expected_state == "WAITING_METADATA":
        assert result["waiting_metadata"] == 1
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    state_update = [
        event for event in harness.log
        if event["kind"] == "execute" and expected_state in event["sql"]
        and (expected_reason in event["sql"] or event["params"].get("reason") == expected_reason)
    ]
    assert len(state_update) == 1
    if expected_state == "WAITING_METADATA":
        assert state_update[0]["params"]["id"] == row["id"]
    else:
        assert state_update[0]["params"]["ids"] == [row["id"]]
        assert "applied_at=NULL" in state_update[0]["sql"]


@pytest.mark.asyncio
async def test_mapping_origin_conflict_quarantines_without_td_canonical_write_or_ack(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    other_origin, other_tenant = uuid4(), uuid4()
    source, mapped = uuid4(), uuid4()
    live = _inbox_row(scope, stream_kind="latest_signal", event_key="conflict-live", source_id=source, seq=1)
    hist = _inbox_row(
        scope, stream_kind="signal_operational", event_key="conflict-hist",
        source_id=source, seq=2, event_time=NOW - timedelta(minutes=1),
    )
    harness = _Harness(
        [live, hist],
        {(*scope, "signal", source): mapped},
        {scope: "LEGACY"},
        old_latest={(scope[0], mapped, "signal"): {
            "origin_installation_id": other_origin,
            "origin_tenant_id": other_tenant,
            "origin_epoch": 1,
            "event_time": NOW - timedelta(days=1),
            "ordering_key": delivery._replica_order_key(1, NOW - timedelta(days=1), 1),
        }},
    )
    session = _install(monkeypatch, harness)
    td_client = _TDClient(harness.log, _TDResult(succeeded_ids=[str(hist["id"])]))

    result = await delivery.run_center_materializer_cycle(session, td_client=td_client)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any(event["kind"] == "td_write" for event in harness.log)
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_history_records" in event.get("sql", "") for event in harness.log)
    assert not any("INSERT INTO replica_source_capabilities" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("UPDATE replication_checkpoints" in event.get("sql", "") for event in harness.log)
    quarantined = [event for event in harness.log if event["kind"] == "execute" and "MAPPING_ORIGIN_CONFLICT" in event["sql"]]
    assert len(quarantined) == 1
    assert "state='QUARANTINED'" in quarantined[0]["sql"] and "applied_at=NULL" in quarantined[0]["sql"]
    assert set(quarantined[0]["params"]["ids"]) == {live["id"], hist["id"]}


@pytest.mark.asyncio
async def test_defensive_same_origin_latest_conflict_is_not_acked(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="latest_signal", event_key="latest-conflict", source_id=source, seq=1)
    harness = _Harness(
        [row],
        {(*scope, "signal", source): mapped},
        {scope: "LEGACY"},
        latest_conflicts={(scope[0], mapped, "signal")},
    )
    session = _install(monkeypatch, harness)

    result = await delivery.run_center_materializer_cycle(session)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    latest_sqls = [event["sql"] for event in harness.log if "INSERT INTO replica_latest" in event.get("sql", "")]
    assert len(latest_sqls) == 1
    assert "WHERE replica_latest.origin_installation_id = EXCLUDED.origin_installation_id" in latest_sqls[0]
    assert "AND replica_latest.origin_tenant_id = EXCLUDED.origin_tenant_id" in latest_sqls[0]
    assert not any("INSERT INTO replica_source_capabilities" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    assert not any("DELETE FROM" in event.get("sql", "").upper() for event in harness.log)
    quarantined = [event for event in harness.log if event["kind"] == "execute" and "MAPPING_ORIGIN_CONFLICT" in event["sql"]]
    assert len(quarantined) == 1 and quarantined[0]["params"]["ids"] == [row["id"]]
    assert any(event["kind"] == "fetch_all" and "IS DISTINCT FROM k.exp_oiid" in event["sql"] for event in harness.log)


@pytest.mark.asyncio
async def test_duplicate_center_identity_mapping_is_quarantined_without_ack(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    tid, otid = scope[0], scope[2]
    source_a, source_b, shared_mapped = uuid4(), uuid4(), uuid4()
    row_a = _inbox_row(scope, stream_kind="latest_signal", event_key="dup-map-a", source_id=source_a, seq=1)
    row_b = _inbox_row(scope, stream_kind="latest_signal", event_key="dup-map-b", source_id=source_b, seq=2)
    harness = _Harness(
        [row_a, row_b],
        {(*scope, "signal", source_a): shared_mapped, (*scope, "signal", source_b): shared_mapped},
        {scope: "LEGACY"},
    )
    session = _install(monkeypatch, harness)

    result = await delivery.run_center_materializer_cycle(session)

    assert result == {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    assert not any("INSERT INTO replica_latest" in event.get("sql", "") for event in harness.log)
    assert not any("state='APPLIED'" in event.get("sql", "") or "state = 'APPLIED'" in event.get("sql", "") for event in harness.log)
    quarantined = [event for event in harness.log if event["kind"] == "execute" and "MAPPING_ORIGIN_CONFLICT" in event["sql"]]
    assert len(quarantined) == 1
    assert set(quarantined[0]["params"]["ids"]) == {row_a["id"], row_b["id"]}


@pytest.mark.asyncio
async def test_history_catchup_batches_only_confirmed_rows_and_preserves_gaps(monkeypatch):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    rows = [
        _inbox_row(scope, stream_kind="signal_operational", event_key=f"h-{seq}", source_id=source,
                   seq=seq, event_time=NOW - timedelta(seconds=offset))
        for seq, offset in enumerate((5, 30, 1, 12), 1)
    ]
    for row in rows:
        row["stream_generation"] = rows[0]["stream_generation"]
    harness = _Harness(rows, {(*scope, "signal", source): mapped}, {scope: "WSS_V1"})
    session = _install(monkeypatch, harness)
    confirmed = [str(row["id"]) for row in rows if row["seq"] != 2]
    client = _TDClient(harness.log, _TDResult(
        succeeded_ids=confirmed, failures=[SimpleNamespace(item_id=str(rows[1]["id"]), retryable=True)]
    ))
    summary = await delivery.run_center_materializer_cycle(session, td_client=client)
    assert summary["applied"] == 3 and summary["td_failed"] == 1

    def writes(fragment):
        return [event["params"] for event in harness.log if fragment in event.get("sql", "")]

    batch, = writes("INSERT INTO replica_history_records")
    assert {record["ek"] for record in batch} == {"h-1", "h-3", "h-4"}
    bounds, = writes("INSERT INTO replica_source_capabilities")
    assert bounds["start"] == NOW - timedelta(seconds=12)
    assert bounds["end"] == NOW - timedelta(seconds=1)
    ack, = writes("td_applied = :tda")
    assert ack["tda"] is True and {str(rid) for rid in ack["ids"]} == set(confirmed)
    checkpoint, = writes("UPDATE replication_checkpoints")
    assert checkpoint["ca"] == 1
    assert json.loads(checkpoint["ar"]) == [[3, 4]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("epoch", "reason"), [(1, "EPOCH_FENCED"), (3, "EPOCH_PENDING")])
async def test_epoch_mismatch_never_advances_applied_or_writes_td(monkeypatch, epoch, reason):
    scope = (uuid4(), uuid4(), uuid4())
    source, mapped = uuid4(), uuid4()
    row = _inbox_row(scope, stream_kind="signal_operational", event_key="epoch-race", source_id=source)
    row["source_epoch"] = epoch
    harness = _Harness([row], {(*scope, "signal", source): mapped}, {scope: "LEGACY"})
    session = _install(monkeypatch, harness)
    td = _TDClient(harness.log, _TDResult(succeeded_ids=[str(row["id"])]))

    async def epoch_two(_session, sql, params):
        if "FROM replica_origin_epochs" in sql:
            return {"current_epoch": 2}
        return await harness.fetch_one(_session, sql, params)

    monkeypatch.setattr(delivery, "fetch_one", epoch_two)
    result = await delivery._materialize_peer_rows(session, [row], td_client=td)
    assert result["applied"] == 0 and result["fenced"] == int(epoch == 1)
    assert result["waiting_metadata"] == int(epoch == 3)
    assert not any(event["kind"] == "td_write" for event in harness.log)
    updates = [e for e in harness.log if "UPDATE replication_inbox" in e.get("sql", "")]
    assert len(updates) == 1
    assert reason == updates[0]["params"].get("reason") or reason in updates[0]["sql"]
    assert not any("INSERT INTO replication_checkpoints" in e.get("sql", "") for e in harness.log)
