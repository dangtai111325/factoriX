"""Regression tests for review_edge.md findings EDGE-001 through EDGE-023 and scenarios R01-R26."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.fleet import service as fleet_svc
from factorix.application.fleet.endpoint_policy import set_test_requester
from factorix.application.replication.read_access import ReadGrant
from factorix.application.replication import adapters, catalog_export, delivery, policy
from factorix.platform.tdengine import (
    REPLICA_STABLE_COL_TYPES,
    TDEngineClient,
    TDEngineConfig,
    replica_subtable_name,
)
from factorix.transport.background.leader import BackgroundLeaderLock


def _legacy_peer_rows(params: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "tid": tid,
            "oiid": oiid,
            "otid": otid,
            "peer_trust_id": uuid4(),
            "live_transport": "LEGACY",
        }
        for tid, oiid, otid in zip(params["tids"], params["oiids"], params["otids"])
    ]


def test_r13_filter_model_body_strips_denied_nested_fields() -> None:
    """R13 / EDGE-009: Nested model fields denied by policy are stripped before replication."""
    body = {
        "temperature": 68.5,
        "secret": {"cost": 123.45, "margin": 0.42},
        "nested": {"ok": 1, "private_note": "do-not-share"},
    }
    pol = {
        "default_mode": "FULL_HISTORY",
        "rules": [
            {"selector_kind": "field", "selector_id": "m1", "field_path": "secret.cost", "mode": "LOCAL_ONLY"},
            {"selector_kind": "field", "selector_id": "m1", "field_path": "secret.margin", "mode": "LOCAL_ONLY"},
            {"selector_kind": "field", "selector_id": "m1", "field_path": "nested.private_note", "mode": "LOCAL_ONLY"},
        ],
    }
    sanitized, excluded = policy.filter_model_body(
        body,
        model_id="m1",
        resource_id="r1",
        ancestors=["parent-1"],
        export_scope={"mode": "ALL"},
        policy=pol,
    )
    assert sanitized == {"temperature": 68.5, "nested": {"ok": 1}}
    assert set(excluded) == {"secret.cost", "secret.margin", "nested.private_note"}


def test_r14_policy_authorization_respects_ancestors_and_updates() -> None:
    """R14 / EDGE-009: Policy authorization honors ancestor chain & LOCAL_ONLY overrides."""
    pol_full = {
        "default_mode": "LOCAL_ONLY",
        "rules": [{"selector_kind": "resource", "selector_id": "plant-1", "mode": "FULL_HISTORY", "history_modes": ["signal_operational"]}],
    }
    assert policy.is_record_authorized(
        stream_kind="signal_operational",
        export_scope={"mode": "ALL"},
        policy=pol_full,
        resource_id="machine-1",
        ancestor_resource_ids=["line-1", "plant-1"],
        source_kind="signal",
        source_id="sig-1",
    )
    # Now switch signal to LOCAL_ONLY -> send-time revalidation must block
    pol_denied = {
        "default_mode": "FULL_HISTORY",
        "rules": [{"selector_kind": "signal", "selector_id": "sig-1", "mode": "LOCAL_ONLY"}],
    }
    assert not policy.is_record_authorized(
        stream_kind="signal_operational",
        export_scope={"mode": "ALL"},
        policy=pol_denied,
        resource_id="machine-1",
        ancestor_resource_ids=["line-1", "plant-1"],
        source_kind="signal",
        source_id="sig-1",
    )


def test_checkpoint_advances_contiguous_ranges() -> None:
    """EDGE-019: Sparse range watermark advances contiguously without scanning history."""
    contig, ranges = delivery.advance_contiguous_ranges(0, [], [1, 2, 4, 5])
    assert contig == 2
    assert ranges == [[4, 5]]

    contig2, ranges2 = delivery.advance_contiguous_ranges(contig, ranges, [3, 6])
    assert contig2 == 6
    assert ranges2 == []

    # Out-of-order with gap
    contig3, ranges3 = delivery.advance_contiguous_ranges(6, ranges2, [9, 10, 8])
    assert contig3 == 6
    assert ranges3 == [[8, 10]]


def test_r05_r04_replica_tdengine_schema_has_composite_key_and_isolated_subtable() -> None:
    """R04 / R05 / EDGE-005: Replica STables preserve typed values and stream-kind isolation."""
    assert set(REPLICA_STABLE_COL_TYPES.keys()) == {"rep_float64", "rep_int64", "rep_bool", "rep_string", "rep_json"}
    assert REPLICA_STABLE_COL_TYPES["rep_int64"] == "BIGINT"
    assert REPLICA_STABLE_COL_TYPES["rep_json"] == "VARCHAR(48000)"

    mid = uuid4()
    sub_op = replica_subtable_name("signal_operational", "int64", mid)
    sub_rec = replica_subtable_name("signal_recorded", "int64", mid)
    assert sub_op != sub_rec
    assert mid.hex in sub_op and mid.hex in sub_rec


@pytest.mark.asyncio
async def test_r18_catalog_snapshot_bounded_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """R18 / EDGE-012: 100k-style large signal list splits into strictly bounded chunks <= chunk_size & 512KiB."""
    tid = uuid4()
    oiid = uuid4()
    rid = uuid4()
    fake_resources = [{"id": rid, "parent_id": None, "type_id": uuid4(), "type_key": "MACHINE", "code": "M1", "name": "Machine 1", "description": "", "status": "ACTIVE", "version": 1}]
    fake_signals = [
        {"id": uuid4(), "resource_id": rid, "key": f"sig_{i}", "display_name": f"Signal {i}", "data_type": "float64", "unit": "C", "expected_interval_ms": 1000, "status": "ACTIVE", "version": 1}
        for i in range(1250)
    ]

    async def fake_fetch_all(_session: Any, sql: str, _params: Any = None) -> list[dict[str, Any]]:
        if "FROM resources" in sql:
            return fake_resources
        if "FROM signal_definitions" in sql:
            return fake_signals
        return []

    async def fake_fetch_one(_session: Any, _sql: str, _params: Any = None) -> dict[str, Any]:
        return {"max_rev": 5, "high_water": 10}

    monkeypatch.setattr(catalog_export, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(catalog_export, "fetch_one", fake_fetch_one)

    snap = await catalog_export.build_catalog_snapshot(
        None,  # type: ignore[arg-type]
        tenant_id=tid,
        origin_installation_id=oiid,
        export_scope={"mode": "ALL"},
        chunk_size=300,
    )
    assert snap["manifest"]["chunk_count"] == 5  # 1250 / 300 = 5 chunks
    assert snap["manifest"]["content_hash"] == catalog_export.canonical_hash([ch["payload"] for ch in snap["chunks"]])
    for ch in snap["chunks"]:
        assert len(ch["payload"]["signals"]) <= 300
        assert len(catalog_export.canonical_json(ch["payload"]).encode("utf-8")) <= 512 * 1024
        assert ch["chunk_hash"] == catalog_export.canonical_hash(ch["payload"])

    # Escaped Unicode can exceed the byte limit even when the character count fits.
    del fake_signals[2:]
    for signal in fake_signals:
        signal["display_name"] = "\u0111" * 50_000
    split = await catalog_export.build_catalog_snapshot(None, tenant_id=tid, origin_installation_id=oiid)  # type: ignore[arg-type]
    payloads = [ch["payload"] for ch in split["chunks"]]
    assert split["manifest"]["content_hash"] == catalog_export.canonical_hash(payloads)
    assert [s["origin_id"] for payload in payloads for s in payload["signals"]] == [str(s["id"]) for s in fake_signals]
    assert sum(len(payload["resources"]) for payload in payloads) == 1
    for ch in split["chunks"]:
        payload = ch["payload"]
        assert sum(len(rows) for rows in payload.values() if isinstance(rows, list)) <= 250
        assert len(payload["signals"]) <= 1
        assert len(catalog_export.canonical_json(payload).encode("utf-8")) <= 512 * 1024
        assert ch["chunk_hash"] == catalog_export.canonical_hash(payload)

    fake_signals[0]["display_name"] = "\u0111" * 100_000
    from factorix.platform.errors import AppError

    with pytest.raises(AppError, match="exceeds the chunk payload limit"):
        await catalog_export.build_catalog_snapshot(None, tenant_id=tid, origin_installation_id=oiid)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_r21_single_leader_lock_and_entrypoint_config() -> None:
    """R21 / EDGE-015: BackgroundLeaderLock handles non-PG cleanly and entrypoint sets single worker."""
    lock = BackgroundLeaderLock(None)
    assert await lock.acquire() is True
    await lock.release()

    repo_root = Path(__file__).resolve().parents[5]
    ep_text = (repo_root / "infrastructure/docker/entrypoint.sh").read_text(encoding="utf-8")
    assert "FACTORIX_RUN_BACKGROUND_WORKERS=true" in ep_text
    assert "FACTORIX_RUN_BACKGROUND_WORKERS=false" in ep_text
    # EDGE-025: embedded PostgreSQL must keep full durability; the tuner rewrites any legacy line instead.
    assert "synchronous_commit = off" not in ep_text
    assert "synchronous_commit = on" in ep_text


@pytest.mark.asyncio
async def test_ui_6_2_probe_edge_discovers_tls_from_8080(monkeypatch: pytest.MonkeyPatch) -> None:
    """UI 6.2: Probing Edge on port 8080 discovers HTTPS:8443 and extracts real TLS fingerprint."""
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    seen_urls: list[str] = []

    async def fake_get_profile(_session: Any) -> dict[str, Any]:
        return {"installation_id": str(uuid4()), "role": "CENTER"}

    async def fake_requester(base: str, path: str, **_kw: Any) -> tuple[int, dict[str, Any], str]:
        seen_urls.append(f"{base}{path}")
        if base.startswith("http://"):
            return 200, {"installation_id": str(uuid4()), "role": "EDGE", "advertised_endpoint": "https://127.0.0.1:8443"}, ""
        return (
            200,
            {
                "installation_id": "11111111-1111-1111-1111-111111111111",
                "role": "EDGE",
                "display_name": "Plant A",
                "protocol_min": 1,
                "protocol_max": 1,
                "pairing_available": True,
            },
            "a" * 64,
        )

    monkeypatch.setattr(fleet_svc, "get_profile", fake_get_profile)
    set_test_requester(fake_requester)
    try:
        res = await fleet_svc.probe_edge(None, host="127.0.0.1", port=8080)  # type: ignore[arg-type]
        assert res["reachable"] is True
        assert res["endpoint"] == "https://127.0.0.1:8443"
        assert res["tls_fingerprint"] == "a" * 64
        assert any(u.startswith("https://127.0.0.1:8443") for u in seen_urls)
    finally:
        set_test_requester(None)


@pytest.mark.asyncio
async def test_r15_partial_coverage_when_window_exceeds_replicated_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """R15 / EDGE-010: Querying 24h when only 5h is replicated returns PARTIAL, never COMPLETE."""
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    start_dt = now - timedelta(hours=24)
    end_dt = now
    msid = uuid4()
    oiid = uuid4()

    async def fake_safe_one(_session: Any, sql: str, _params: Any = None) -> dict[str, Any] | None:
        if "replica_origin_epochs" in sql:
            return {"current_epoch": 1}
        if "FROM replica_source_capabilities" in sql:
            return {
                "effective_mode": "FULL_HISTORY",
                "policy_excluded": False,
                "replicated_from": now - timedelta(hours=5),
                "replicated_to": now,
                "edge_retained_from": start_dt,
            }
        return None

    async def fake_safe_all(_session: Any, sql: str, _params: Any = None) -> list[dict[str, Any]]:
        if "FROM replica_history_records" in sql:
            return [{"event_time": now - timedelta(hours=1), "value_json": {"v": 42.0}, "source_quality": "GOOD", "stream_kind": "signal_operational"}]
        return []

    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)
    monkeypatch.setattr(adapters, "_optional_rows", fake_safe_all)

    from factorix.modules import history_repository as hrep
    monkeypatch.setattr(hrep, "get_history_provider", lambda: None)

    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={msid: ReadGrant(oiid, "signal")}))
    out = await adapters.query_replica_history(
        None,  # type: ignore[arg-type]
        uuid4(),
        SimpleNamespace(value_type="float64"),
        {
            "mapped_source_id": msid,
            "origin_installation_id": oiid,
            "kind": "signal",
            "provenance": {"effective_mode": "FULL_HISTORY"},
        },
        start_dt,
        end_dt,
        1000,
    )
    assert out["coverage"] == "PARTIAL"
    assert out["total"] == 1


@pytest.mark.asyncio
async def test_outbox_capacity_records_a_gap_without_enqueueing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A full outbox records a capacity gap instead of enqueueing."""
    from factorix.application.replication import capture

    tid = uuid4()
    oiid = uuid4()
    sig_id = uuid4()
    gaps: list[dict[str, Any]] = []
    outbox_inserts: list[dict[str, Any]] = []

    async def fake_get_profile(_session: Any) -> dict[str, Any]:
        return {"role": "EDGE", "installation_id": str(oiid)}

    async def fake_fetch_one(_session: Any, sql: str, _params: Any = None) -> dict[str, Any] | None:
        if "FROM peer_trust" in sql:
            return {"id": uuid4(), "pending_outbox_bytes": 1000, "export_scope_json": {"mode": "ALL"}}
        if "FROM sync_policies" in sql:
            return {"policy_revision": 1, "default_mode": "FULL_HISTORY", "rules_json": [], "max_outbox_bytes": 500}
        if "FROM signal_definitions" in sql:
            return {"resource_id": uuid4()}
        return None

    async def fake_fetch_all(_session: Any, _sql: str, _params: Any = None) -> list[dict[str, Any]]:
        return []

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        if "INSERT INTO replication_gap" in sql:
            gaps.append(params)
        elif "INSERT INTO replication_outbox" in sql:
            outbox_inserts.append(params)

    monkeypatch.setattr(capture, "get_profile", fake_get_profile)
    monkeypatch.setattr(capture, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(capture, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(capture, "execute", fake_execute)
    monkeypatch.setattr(capture, "sync_quota_bytes", lambda: 500)

    res = await capture.capture_records(
        None,  # type: ignore[arg-type]
        tenant_id=tid,
        records=[{
            "stream_kind": "signal_operational",
            "source_kind": "signal",
            "source_id": sig_id,
            "event_key": "ek-quota-1",
            "event_time": datetime.now(timezone.utc),
            "value": 12.3,
            "quality": "GOOD",
            "data_type": "float64",
        }],
    )
    assert res["quota_gaps"] >= 1
    assert outbox_inserts == []
    assert any(g.get("reason") == "SYNC_CAPACITY_EXCEEDED" for g in gaps)


@pytest.mark.asyncio
async def test_catalog_snapshot_includes_storage_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    """EDGE-014: storage inventory exports the real schema, retention and recording counts.

    ``size_bytes`` stays ``None`` on purpose: neither PostgreSQL metadata nor the TDengine WS
    interface exposes a per-subtable byte size, and a fabricated number would be worse than an
    explicit null.
    """
    tid = uuid4()
    oiid = uuid4()
    rid = uuid4()
    so_id = uuid4()
    schema_json = {"keep_days": 30, "columns": [{"name": "value_f64", "type": "float"}],
                   "tags": [{"name": "machine_ref", "type": "varchar"}]}

    async def fake_fetch_all(_session: Any, sql: str, _params: Any = None) -> list[dict[str, Any]]:
        if "FROM resources" in sql:
            return [{"id": rid, "parent_id": None, "type_id": uuid4(), "type_key": "MACHINE", "code": "M1", "name": "M1", "description": "", "status": "ACTIVE", "version": 1}]
        if "FROM storage_objects" in sql:
            return [{"id": so_id, "name": "telemetry_pg", "kind": "PG_TABLE", "type": "PG_TABLE", "physical_db": "db1", "physical_name": "t1", "schema_json": schema_json, "tags_json": {}, "resource_id": rid, "status": "ACTIVE", "version": 1}]
        if "FROM storage_bindings" in sql:
            return [{"physical_db": "db1", "physical_subtable": "t1", "cnt": 2}]
        return []

    async def fake_fetch_one(_session: Any, _sql: str, _params: Any = None) -> dict[str, Any]:
        return {"max_rev": 2, "high_water": 4}

    monkeypatch.setattr(catalog_export, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(catalog_export, "fetch_one", fake_fetch_one)

    snap = await catalog_export.build_catalog_snapshot(
        None,  # type: ignore[arg-type]
        tenant_id=tid,
        origin_installation_id=oiid,
        export_scope={"mode": "ALL"},
        chunk_size=100,
    )
    assert snap["chunks"]
    inventory = next(ch["payload"]["storage_inventory"] for ch in snap["chunks"] if ch["payload"].get("storage_inventory"))
    exported = next(item for item in inventory if item["origin_id"] == str(so_id))
    assert exported["schema"] == schema_json
    assert exported["retention_days"] == 30
    assert exported["recorded_sources_count"] == 2
    assert exported["size_bytes"] is None


@pytest.mark.asyncio
async def test_r10_model_recorded_representation_is_forwarded_to_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorder adapter forwards a model_recorded representation to capture."""
    from factorix.application.replication import capture

    captured_calls: list[dict[str, Any]] = []

    async def fake_capture_records(_session: Any, *, tenant_id: UUID, records: list[dict[str, Any]], confirm_ready: bool = True) -> dict[str, int]:
        captured_calls.extend(records)
        return {"captured": len(records), "skipped_policy": 0, "quota_gaps": 0}

    monkeypatch.setattr(capture, "capture_records", fake_capture_records)
    await capture.capture_model_recorded_safely(
        None,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        recorded_rows=[{
            "model_id": uuid4(),
            "resource_id": uuid4(),
            "field_path": "temperature",
            "event_key": "ek-rec-1",
            "value": 75.0,
            "ts": datetime.now(timezone.utc),
        }],
    )
    assert len(captured_calls) == 1
    assert captured_calls[0]["stream_kind"] == "model_recorded"


@pytest.mark.asyncio
async def test_replication_rejects_invalid_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    """An invalid envelope is rejected before it enters the inbox."""
    center_inst = uuid4()
    edge_inst = uuid4()
    tid = uuid4()
    otid = uuid4()
    peer_ctx = {"tenant_id": tid, "origin_installation_id": edge_inst, "origin_tenant_id": otid, "fleet_installation_id": None}

    async def fake_get_profile(_session: Any) -> dict[str, Any]:
        return {"role": "CENTER", "installation_id": str(center_inst)}

    async def fake_fetch_one(_session: Any, _sql: str, _params: Any = None) -> dict[str, Any] | None:
        return None

    async def fake_execute(_session: Any, _sql: str, _params: Any = None) -> None:
        return None

    monkeypatch.setattr(delivery, "get_profile", fake_get_profile)
    monkeypatch.setattr(delivery, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(delivery, "execute", fake_execute)

    # An invalid envelope must not enter the inbox.
    res = await delivery.ingest_replication_batch(
        None,  # type: ignore[arg-type]
        peer=peer_ctx,
        body={"batch_id": "b1", "events": [{"stream_kind": "signal_operational", "stream_generation": str(uuid4()), "seq": 1, "source_kind": "signal", "origin_source_id": str(uuid4()), "event_key": "ek1", "content_hash": "bad", "payload": {"value": 1}}]},
    )
    assert res["results"][0]["status"] == "REJECTED"


@pytest.mark.asyncio
async def test_center_pause_remains_effective_and_rotation_confirmation_returns_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify local resume while Center is paused and the credential confirmation response."""
    updates: list[tuple[str, dict[str, Any]]] = []
    tid = uuid4()
    trust_id = uuid4()
    edge_inst = uuid4()

    async def fake_get_profile(_session: Any) -> dict[str, Any]:
        return {"role": "EDGE", "installation_id": str(edge_inst), "tenant_id": str(tid)}

    async def fake_fetch_one(_session: Any, sql: str, _params: Any = None) -> dict[str, Any] | None:
        if "SELECT rotation_state FROM peer_trust" in sql:
            return {"rotation_state": "CONFIRMED"}
        if "FROM peer_trust" in sql:
            return {"id": trust_id, "local_paused": False, "center_paused": True, "security_suspended": False, "sync_paused": True}
        if "FROM fleet_installations" in sql:
            return {"id": uuid4(), "credential_state": "DELIVERED", "pending_credential_fingerprint": "fp-new"}
        return None

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        updates.append((sql, params))

    async def fake_audit(*_a: Any, **_kw: Any) -> None:
        return None

    async def fake_sync_tx(*_a: Any, **_kw: Any) -> None:
        return None

    async def fake_get_sync_status(_session: Any, *, tenant_id: UUID) -> dict[str, Any]:
        return {"local_paused": False, "center_paused": True, "security_suspended": False, "effective_paused": True}

    monkeypatch.setattr(fleet_svc, "get_profile", fake_get_profile)
    monkeypatch.setattr(fleet_svc, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(fleet_svc, "execute", fake_execute)
    monkeypatch.setattr(fleet_svc, "audit", fake_audit)
    monkeypatch.setattr(fleet_svc, "_sync_tx", fake_sync_tx)
    monkeypatch.setattr(fleet_svc, "get_sync_status", fake_get_sync_status)

    # Resuming locally does not lift the independent Center pause.
    pause_res = await fleet_svc.set_edge_paused_on_edge(None, tenant_id=tid, actor_id=uuid4(), paused=False)  # type: ignore[arg-type]
    assert pause_res["center_paused"] is True
    assert pause_res["effective_paused"] is True
    assert any("sync_paused = :ep" in sql and params["ep"] is True for sql, params in updates)

    # A credential confirmation returns the corresponding status.
    cred = uuid4()
    cred_res = await fleet_svc.confirm_credential_rotation(
        None,  # type: ignore[arg-type]
        peer={"tenant_id": tid, "origin_installation_id": edge_inst, "fleet_installation_id": uuid4(), "credential_id": cred,
              "peer_trust_id": trust_id, "origin_tenant_id": uuid4(), "key_version": 2},
        body={"credential_id": str(cred)},
    )
    assert cred_res["status"] == "CONFIRMED"



@pytest.mark.asyncio
async def test_r01_failed_outbox_capture_records_explicit_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from factorix.application.replication import capture
    from factorix.platform import db

    tenant_id, installation_id, signal_id = uuid4(), uuid4(), uuid4()
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    @asynccontextmanager
    async def open_session():
        yield session

    fail_capture = AsyncMock(side_effect=RuntimeError("outbox fixture failure"))
    write_gap = AsyncMock()
    monkeypatch.setattr(db, "session_factory", lambda: open_session)
    monkeypatch.setattr(capture, "fetch_one", AsyncMock(return_value={"id": uuid4()}))
    monkeypatch.setattr(capture, "get_profile", AsyncMock(return_value={"installation_id": installation_id}))
    monkeypatch.setattr(capture, "capture_records", fail_capture)
    monkeypatch.setattr(capture, "execute", write_gap)

    with pytest.raises(capture.CaptureFailedWithDurableGapError, match="Durable replication capture failed") as error:
        await capture.capture_ingestion_batch_safely(
            tenant_id, [], [{"signal_id": signal_id, "event_uid": "fixture-1", "event_time": timestamp, "data_epoch": 7}]
        )

    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()
    write_gap.assert_awaited_once()
    _, sql, params = write_gap.await_args.args
    assert "INSERT INTO replication_gap_ranges" in sql and "'CAPTURE_FAILED'" in sql
    assert error.value.gap_count == 1
    assert (params["tid"], params["oid"], params["sid"], params["stream"], params["epoch"], params["cnt"]) == (
        tenant_id, installation_id, signal_id, "signal_operational", 7, 1
    )
    assert params["fts"] == params["tts"] == timestamp


@pytest.mark.asyncio
async def test_r03_tdengine_outage_does_not_apply_history_or_advance_checkpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    tenant_id, origin_id, origin_tenant, mapped_id, inbox_id = (uuid4() for _ in range(5))
    row = {
        "id": inbox_id, "tenant_id": tenant_id, "origin_installation_id": origin_id,
        "origin_tenant_id": origin_tenant, "stream_kind": "signal_operational",
        "stream_generation": uuid4(), "seq": 1, "source_kind": "signal",
        "origin_source_id": uuid4(), "source_epoch": 1, "policy_revision": 1,
        "payload_json": {"value": 12.5, "data_type": "float64", "quality": "GOOD"},
        "event_key": "history-fixture", "content_hash": "fixture-hash", "state": "RECEIVED",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    session = SimpleNamespace(commit=AsyncMock())
    td_write = AsyncMock(side_effect=ConnectionError("TDengine not available"))
    execute = AsyncMock()

    async def fetch_one(_session, sql, _params):
        if "FROM replica_identity_map" in sql:
            return {"center_id": mapped_id, "project_exists": True, "accessible": True,
                    "status": "ACTIVE", "mapped_resource_id": None, "retired": False}
        if "FROM replication_inbox" in sql:
            return row
        return None

    async def fetch_all(_session, sql, params):
        if "peer_trust" in sql and "live_transport" in sql:
            return _legacy_peer_rows(params)
        return [row] if "state = 'RECEIVED'" in sql or "FROM replication_inbox" in sql and "event_key" in sql else []

    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(tdengine_dsn="configured"))
    monkeypatch.setattr(delivery, "fetch_one", fetch_one)
    monkeypatch.setattr(delivery, "fetch_all", fetch_all)
    monkeypatch.setattr(delivery, "execute", execute)

    result = await delivery.run_center_materializer_cycle(session, td_client=SimpleNamespace(write_replica_records=td_write))

    td_write.assert_awaited_once()
    assert td_write.await_args.args[1][0]["inbox_id"] == str(inbox_id)
    assert result["applied"] == 0
    assert result["td_failed"] == 1
    assert not any(
        "UPDATE replication_inbox" in call.args[1] or "contiguous_applied =" in call.args[1]
        for call in execute.await_args_list
    )


@pytest.mark.asyncio
async def test_r09_calculated_outputs_enter_operational_history_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from factorix.application.replication import capture
    from factorix.platform import db

    tenant_id, signal_id = uuid4(), uuid4()
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = SimpleNamespace(commit=AsyncMock())

    @asynccontextmanager
    async def open_session():
        yield session

    enqueue = AsyncMock(return_value={"captured": 2, "skipped_policy": 0, "quota_gaps": 0})
    monkeypatch.setattr(db, "session_factory", lambda: open_session)
    monkeypatch.setattr(capture, "fetch_one", AsyncMock(return_value={"id": uuid4()}))
    monkeypatch.setattr(capture, "capture_records", enqueue)

    result = await capture.capture_ingestion_batch_safely(
        tenant_id, [], [], calc_records=[
            {"signal_id": signal_id, "event_uid": f"formula-{i}", "event_time": timestamp + timedelta(seconds=i),
             "value": i, "value_type": "int64", "data_epoch": 3}
            for i in range(2)
        ],
    )

    enqueue.assert_awaited_once()
    session.commit.assert_awaited_once()
    assert result["captured"] == 2
    assert [(r["stream_kind"], r["source_id"], r["event_key"], r["value"], r["source_epoch"])
            for r in enqueue.await_args.kwargs["records"]] == [
        ("signal_operational", signal_id, "formula-0", 0, 3),
        ("signal_operational", signal_id, "formula-1", 1, 3),
    ]


@pytest.mark.asyncio
async def test_r12_model_capture_after_reset_uses_active_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from factorix.application.replication import capture
    from factorix.modules import history_repository

    tenant_id, model_id, resource_id = uuid4(), uuid4(), uuid4()
    session = SimpleNamespace(execute=AsyncMock())
    active_epoch = AsyncMock(return_value=2)
    enqueue = AsyncMock()
    monkeypatch.setattr(history_repository, "_active_epoch_for", active_epoch)
    monkeypatch.setattr(capture, "fetch_one", AsyncMock(return_value={"resource_id": resource_id, "version": 3}))
    monkeypatch.setattr(capture, "capture_records", enqueue)

    await capture.capture_model_samples_safely(session, [{"tenant_id": tenant_id, "group_id": model_id, "body": {"t": 21}}])

    active_epoch.assert_awaited_once_with(session, tenant_id)
    enqueue.assert_awaited_once()
    records = enqueue.await_args.kwargs["records"]
    assert [(r["stream_kind"], r["source_epoch"], r["source_id"], r["value"]) for r in records] == [
        ("latest_model", 2, model_id, {"t": 21}),
        ("model_snapshot", 2, model_id, {"t": 21}),
    ]


@pytest.mark.asyncio
async def test_r11_pending_epoch_transition_retries_after_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    tenant_id, transition_id, origin = uuid4(), uuid4(), uuid4()
    cutoff = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pending = {
        "id": transition_id, "previous_epoch": 1, "new_epoch": 2,
        "cutoff_at": cutoff, "reason": "TELEMETRY_RESET",
    }
    trust = {"tenant_id": tenant_id, "encrypted_token": b"fixture", "peer_endpoint": "https://center.example.invalid", "peer_tls_fingerprint": "fixture"}
    session = SimpleNamespace(commit=AsyncMock())
    fetch = AsyncMock(side_effect=[
        ConnectionError("offline"), (200, {"status": "FENCED", "current_epoch": 2, "origin_installation_id": str(origin)}, "fixture"),
    ])
    execute = AsyncMock()
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key="fixture"))
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(return_value=trust))
    monkeypatch.setattr(delivery, "fetch_all", AsyncMock(return_value=[pending]))
    monkeypatch.setattr(delivery, "fetch_peer_json", fetch)
    monkeypatch.setattr(delivery, "execute", execute)

    assert await delivery.flush_pending_epoch_transitions(session) == 0
    first = execute.await_args
    assert "last_error" in first.args[1] and "DELIVERED" not in first.args[1]
    assert first.args[2] == {"id": transition_id, "err": "PEER_UNREACHABLE"}

    assert await delivery.flush_pending_epoch_transitions(session) == 1
    assert fetch.await_count == 2
    assert all(call.kwargs["json_body"] == {"previous_epoch": 1, "new_epoch": 2, "cutoff_at": cutoff.isoformat(), "reason": "TELEMETRY_RESET"}
               for call in fetch.await_args_list)
    assert "state = 'DELIVERED'" in execute.await_args.args[1]
    assert execute.await_args.args[2]["id"] == transition_id
    assert session.commit.await_count == 4


@pytest.mark.asyncio
async def test_r08_edge_polls_and_executes_queued_backfill_after_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    tenant_id, edge_id, job_id = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stop = start + timedelta(days=30)
    job = {"id": str(job_id), "client_request_id": "queued-offline", "history_mode": "signal_operational",
           "from_ts": start.isoformat(), "to_ts": stop.isoformat(), "status": "QUEUED"}
    trust = {"tenant_id": tenant_id, "encrypted_token": b"fixture", "peer_endpoint": "https://center.example.invalid",
             "peer_tls_fingerprint": "fixture"}
    session = SimpleNamespace(commit=AsyncMock())
    request = AsyncMock(side_effect=[(503, {}, "fixture"), (200, {"jobs": [job]}, "fixture"), (200, {}, "fixture")])
    run = AsyncMock(return_value={"status": "COMPLETE", "produced_count": 10, "cursor_json": {"page": 1}})
    persist = AsyncMock()
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": edge_id}))
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[trust, trust, None]))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key="fixture"))
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    monkeypatch.setattr(delivery, "fetch_peer_json", request)
    monkeypatch.setattr(delivery, "execute", persist)
    monkeypatch.setattr(delivery, "run_backfill_job_on_edge", run)

    assert await delivery.poll_and_run_backfill_jobs_on_edge(session) == 0
    run.assert_not_awaited()
    persist.assert_not_awaited()

    assert await delivery.poll_and_run_backfill_jobs_on_edge(session) == 1
    persist.assert_awaited_once()
    assert persist.await_args.args[2]["fts"] == start
    assert persist.await_args.args[2]["tts"] == stop
    run.assert_awaited_once_with(session, tenant_id=tenant_id, job_id=job_id)
    session.commit.assert_awaited_once()
    assert [call.args[1] for call in request.await_args_list] == [
        "/api/v1/replication/backfill/pending", "/api/v1/replication/backfill/pending",
        f"/api/v1/replication/backfill/{job_id}/progress",
    ]
    assert request.await_args.kwargs["json_body"] == {"status": "COMPLETE", "cursor": {"page": 1}, "produced_count": 10, "error_message": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["signal_operational", "model_snapshot"])
async def test_backfill_history_pages_retry_without_advancing(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from unittest.mock import AsyncMock

    from factorix.modules import history_repository as history
    from factorix.platform.tdengine import TDEngineError, to_td_timestamp_us

    tenant, job_id, origin, source, empty_source = (uuid4() for _ in range(5))
    start = datetime(2026, 1, 1, microsecond=123457, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    ts1 = start + timedelta(seconds=1)
    ts2 = ts1 if mode == "signal_operational" else ts1 + timedelta(seconds=1)
    job = dict(id=job_id, origin_installation_id=origin, status="QUEUED", history_mode=mode,
               from_ts=start, to_ts=end, cursor_json={}, produced_count=0, known_count=0, error_message=None)
    session = SimpleNamespace()

    async def fetch_one(_session, sql, _params):
        return dict(job) if "replication_backfill_jobs" in sql else None

    async def update(_session, sql, params):
        if "cursor_json" in sql:
            job.update(status=params["st"], cursor_json=json.loads(params["cjson"]), error_message=None,
                       produced_count=job["produced_count"] + params["pcount"],
                       known_count=job["known_count"] + params["kcount"])
        else:
            assert "produced_count" not in sql and "known_count" not in sql
            job.update(status="RUNNING", error_message=params["err"])

    def row(ts, key):
        return {"ts": ts, "event_uid": key, "val": 1.0, "body_text": '{"value":1}', "data_epoch": 3}

    read = AsyncMock(side_effect=[
        [row(ts1, "a"), row(ts2, "b")],
        TDEngineError("TIMEOUT", "connection timeout: sensitive driver detail"),
        [row(ts2, "b")],
        TDEngineError("MISSING", "Table does not exist"),
    ])
    client = SimpleNamespace(config=SimpleNamespace(db_prefix="test"), query_rows=read)
    monkeypatch.setattr(history, "get_history_provider", lambda: SimpleNamespace(client=client))
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: history.TDengineModelSnapshotProvider(client))
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=3))
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(delivery, "load_resource_ancestors", AsyncMock(return_value={}))
    monkeypatch.setattr(delivery, "fetch_one", fetch_one)
    monkeypatch.setattr(delivery, "fetch_all", AsyncMock(return_value=[{"id": source}, {"id": empty_source}]))
    monkeypatch.setattr(delivery, "execute", update)
    capture = AsyncMock(side_effect=lambda _s, **kw: {"captured": len(kw["records"])})
    monkeypatch.setattr(delivery, "capture_records", capture)

    async def run():
        return await delivery.run_backfill_job_on_edge(session, tenant_id=tenant, job_id=job_id, page_limit=1)

    first = await run()
    assert first["status"] == "RUNNING" and first["produced_count"] == first["known_count"] == 1
    assert first["cursor_json"]["last_ts_us"] == to_td_timestamp_us(ts1)
    assert first["cursor_json"]["source_index"] == 0
    failed = await run()
    assert failed["status"] == "RUNNING" and failed["cursor_json"] == first["cursor_json"]
    assert failed["produced_count"] == failed["known_count"] == 1
    assert 0 < len(failed["error_message"]) <= 300 and "sensitive" not in failed["error_message"]
    assert capture.call_count == 1
    assert (await run())["produced_count"] == 2
    final = await run()
    assert final["status"] == "COMPLETE" and final["error_message"] is None
    assert final["produced_count"] == final["known_count"] == 2
    records = [r for c in capture.call_args_list for r in c.kwargs["records"]]
    assert [r["event_time"] for r in records] == [ts1, ts2]
    assert len({r["event_key"] for r in records}) == 2
    for call in read.call_args_list:
        assert f"`ts` >= {to_td_timestamp_us(start)}" in call.args[0]
        assert f"`ts` < {to_td_timestamp_us(end)}" in call.args[0]
    query = read.call_args_list[1].args[0]
    assert f"`ts` > {to_td_timestamp_us(ts1)}" in query
    assert "`data_epoch` >= 3" in query and "LIMIT 2" in query
    if mode == "signal_operational":
        assert "`event_uid` > 'a'" in query
    else:
        assert "ORDER BY `ts` ASC" in query and f"`ts` < {to_td_timestamp_us(end)}" in query


@pytest.mark.asyncio
async def test_backfill_preview_on_edge_and_center(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from factorix.modules import history_repository as history

    tenant, origin = uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    summary = AsyncMock(return_value={"oldest": start, "newest": end, "observations": 50000})
    monkeypatch.setattr(history, "get_history_provider", lambda: SimpleNamespace(storage_overview_metrics=summary))
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=4))
    profile = AsyncMock(return_value={"role": "EDGE", "installation_id": origin})
    monkeypatch.setattr(delivery, "get_profile", profile)

    async def fetch_one(_session, sql, params):
        assert ":oiid IS NULL" not in sql
        if "replication_outbox" in sql:
            assert "state = 'ACKED'" in sql and params["hm"] == "signal_operational"
            if params["fts"] > end:
                return {}
            return {"rf": start, "rt": end - timedelta(seconds=1)}
        if "sync_policies" in sql:
            return {"rules_json": [{"mode": "LOCAL_ONLY"}]}
        return {"est": None}

    caps = AsyncMock(return_value=[])
    monkeypatch.setattr(delivery, "fetch_all", caps)
    monkeypatch.setattr(delivery, "fetch_one", fetch_one)
    session = SimpleNamespace(execute=object())

    async def preview(left, right):
        return await delivery.preview_backfill_coverage(session, tenant_id=tenant, origin_installation_id=None,
                                                        history_mode="signal_operational", from_ts=left, to_ts=right)

    edge = await preview(start, end)
    summary.assert_awaited_once_with(tenant, active_epoch=4, include_disk=False)
    assert edge["estimated_missing_records"] is None
    assert edge["policy_exclusions"] == 1
    assert edge["local_retained_range"] == {"from": start.isoformat(), "to": end.isoformat()}
    assert edge["already_replicated_range"] == {"from": start.isoformat(), "to": (end - timedelta(seconds=1)).isoformat()}
    later = await preview(end + timedelta(seconds=1), end + timedelta(days=1))
    assert later["estimated_missing_records"] == 0
    assert later["already_replicated_range"] == {"from": None, "to": None}
    from factorix.application.replication import backfill_preview

    profile.return_value = {"role": "CENTER"}
    monkeypatch.setattr(backfill_preview, "fetch_all", caps)
    assert (await preview(start, end))["estimated_missing_records"] is None
    assert caps.call_args.args[2] == {"tid": tenant, "oiid": None, "kind": "signal"}
    with pytest.raises(delivery.AppError) as exc:
        await preview(end, start)
    assert exc.value.code == "INVALID_RANGE"


@pytest.mark.asyncio
async def test_r14_queued_backlog_excluded_at_send_time_after_policy_change(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from factorix.application.replication.policy import is_record_authorized

    tenant, origin, trust_id, source_id, outbox_id = (uuid4() for _ in range(5))
    old_policy = {"default_mode": "FULL_HISTORY", "rules_json": []}
    new_policy = {"default_mode": "LOCAL_ONLY", "rules_json": []}
    trust = {"id": trust_id, "tenant_id": tenant, "encrypted_token": b"fixture", "export_scope_json": {"mode": "ALL"}}
    row = {"id": outbox_id, "stream_kind": "signal_operational", "source_kind": "signal", "source_id": source_id}
    assert is_record_authorized(stream_kind=row["stream_kind"], export_scope=trust["export_scope_json"],
                                policy=old_policy, resource_id=None, ancestor_resource_ids=[],
                                source_kind="signal", source_id=str(source_id), field_path=None)
    session = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[trust, new_policy]))
    monkeypatch.setattr(delivery, "fetch_all", AsyncMock(side_effect=[[], [], [row], []]))
    monkeypatch.setattr(delivery, "_decrement_pending_bytes", AsyncMock())
    monkeypatch.setattr(delivery, "flush_pending_epoch_transitions", AsyncMock())
    monkeypatch.setattr(delivery, "load_resource_ancestors", AsyncMock(return_value={}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key="fixture"))
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    execute, request = AsyncMock(), AsyncMock()
    monkeypatch.setattr(delivery, "execute", execute)
    monkeypatch.setattr(delivery, "fetch_peer_json", request)

    assert (await delivery.run_edge_sender_cycle(session))["sent"] == 0
    request.assert_not_awaited()
    exclusions = [call for call in execute.await_args_list if "POLICY_EXCLUDED" in call.args[1]]
    assert len(exclusions) == 1 and exclusions[0].args[2]["ids"] == [outbox_id]


@pytest.mark.asyncio
async def test_r22_edge_local_pause_survives_center_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    tenant, origin, trust_id = (uuid4() for _ in range(3))
    trust = {"id": trust_id, "tenant_id": tenant, "encrypted_token": b"fixture", "local_paused": True,
             "center_paused": True, "security_suspended": False, "peer_endpoint": "https://center.example.invalid",
             "peer_tls_fingerprint": "fixture"}
    monkeypatch.setattr(fleet_svc, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(fleet_svc, "fetch_one", AsyncMock(side_effect=[trust, None, None, None, None, None]))
    monkeypatch.setattr(fleet_svc, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(fleet_svc, "get_settings", lambda: SimpleNamespace(data_key="fixture", tdengine_dsn="configured"))
    monkeypatch.setattr(fleet_svc, "decrypt_secret", lambda *_: "fixture")
    execute, request = AsyncMock(), AsyncMock(return_value=(200, {"desired_paused": False}, "fixture"))
    monkeypatch.setattr(fleet_svc, "execute", execute)
    monkeypatch.setattr(fleet_svc, "fetch_peer_json", request)

    assert await fleet_svc.send_edge_heartbeat_once(SimpleNamespace(commit=AsyncMock()))
    payload = request.await_args.kwargs["json_body"]
    assert payload["local_paused"] is True and payload["effective_paused"] is True
    assert payload["software_version"] == fleet_svc.SOFTWARE_VERSION
    sql, params = execute.await_args.args[1:]
    assert "local_paused" not in sql
    assert params["cp"] is False and params["ep"] is True


async def _heartbeat_payload(monkeypatch: pytest.MonkeyPatch, *, runtime: list[dict],
                             conn_stats: dict, sync_stats: dict | None = None,
                             trust_overrides: dict[str, Any] | None = None) -> dict:
    """Drive ``send_edge_heartbeat_once`` with real-shaped rows and return the posted body."""
    from unittest.mock import AsyncMock

    tenant, origin, trust_id = (uuid4() for _ in range(3))
    trust = {"id": trust_id, "tenant_id": tenant, "encrypted_token": b"fixture", "local_paused": False,
             "center_paused": False, "security_suspended": False, "pending_outbox_bytes": 2048,
             "last_pushed_catalog_rev": 7, "peer_endpoint": "https://center.example.invalid",
             "peer_tls_fingerprint": "fixture"}
    if trust_overrides:
        trust.update(trust_overrides)
    rows = [trust, conn_stats, {"c": 336},
            sync_stats if sync_stats is not None else {"pending": 3, "quarantined": 1},
            {"good_cnt": 300, "bad_cnt": 36}, {"revision": 0}]
    monkeypatch.setattr(fleet_svc, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(fleet_svc, "fetch_one", AsyncMock(side_effect=rows))
    for item in runtime:
        item.setdefault("last_heartbeat", fleet_svc.utcnow())
    monkeypatch.setattr(fleet_svc, "fetch_all", AsyncMock(side_effect=[runtime, [], []]))
    monkeypatch.setattr(fleet_svc, "get_settings", lambda: SimpleNamespace(data_key="fixture", tdengine_dsn=""))
    monkeypatch.setattr(fleet_svc, "decrypt_secret", lambda *_: "fixture")
    request = AsyncMock(return_value=(200, {"desired_paused": False}, "fixture"))
    monkeypatch.setattr(fleet_svc, "fetch_peer_json", request)
    monkeypatch.setattr(fleet_svc, "execute", AsyncMock())

    assert await fleet_svc.send_edge_heartbeat_once(SimpleNamespace(commit=AsyncMock()))
    return request.await_args.kwargs["json_body"]


@pytest.mark.asyncio
async def test_r22_heartbeat_reports_real_ot_connection_health(monkeypatch: pytest.MonkeyPatch) -> None:
    """EDGE-022: 100 connections with 90 PLCs down must report 10 healthy, not 100."""
    payload = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "OK"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 100, "healthy": 10, "degraded": 90},
    )

    assert payload["local_connections"] == 100
    assert payload["healthy_connections"] == 10
    assert payload["runtime_health"] == "DEGRADED"
    assert payload["axes"]["ot_connection_health"] == {"total": 100, "healthy": 10, "degraded": 90}
    assert payload["axes"]["runtime_health"] == {"acquisition_ok": True, "ingestion_ok": True}
    assert payload["axes"]["storage_health"] == {"postgres_ok": True, "tdengine_ok": False}
    assert payload["axes"]["sync_health"]["pending_bytes"] == 2048
    assert payload["axes"]["sync_health"]["pending_outbox"] is None
    assert payload["axes"]["sync_health"]["quarantined"] is None
    assert set(payload["axes"]) == {"link_health", "runtime_health", "ot_connection_health", "storage_health",
                                    "sync_health", "metadata_health", "data_freshness"}


@pytest.mark.asyncio
async def test_r22_heartbeat_zeroes_connection_health_when_acquisition_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """A running Acquisition process is what turns connection rows into evidence of health."""
    payload = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "DOWN"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 5, "healthy": 5, "degraded": 0},
    )

    assert payload["local_connections"] == 5
    assert payload["healthy_connections"] == 0
    assert payload["acquisition_ok"] is False
    assert payload["runtime_health"] == "DEGRADED"


@pytest.mark.asyncio
async def test_heartbeat_reports_measured_empty_without_false_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "OK"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 1, "healthy": 1, "degraded": 0},
        sync_stats={"oldest_pending": None, "pending_streams": 0},
    )
    sync = payload["axes"]["sync_health"]
    assert sync["pending_outbox"] == 0
    assert sync["pending_streams"] == 0
    assert sync["oldest_pending_s"] is None
    assert sync["pending_bytes"] == 2048
    assert sync["quarantined"] is None
    row = {"sync_state": "UP_TO_DATE", "health_summary_json": {"axes": payload["axes"]}}
    assert fleet_svc._fleet_sync_progress(row) == "EMPTY"
    assert fleet_svc._fleet_sync_state(row) == "UP_TO_DATE"


@pytest.mark.asyncio
async def test_heartbeat_reports_unknown_without_false_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "OK"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 1, "healthy": 1, "degraded": 0},
        sync_stats={"pending": 3, "quarantined": 1},
        trust_overrides={"pending_outbox_bytes": None},
    )
    sync = payload["axes"]["sync_health"]
    assert sync["pending_outbox"] is None
    assert sync["pending_bytes"] is None
    assert sync["pending_streams"] is None
    assert sync["oldest_pending_s"] is None
    row = {"sync_state": "UP_TO_DATE", "health_summary_json": {"axes": payload["axes"]}}
    assert fleet_svc._fleet_sync_progress(row) == "UNKNOWN"
    assert fleet_svc._fleet_sync_state(row) == "UNKNOWN"


@pytest.mark.asyncio
async def test_heartbeat_preserves_measured_light_and_delayed_head_age(monkeypatch: pytest.MonkeyPatch) -> None:
    light = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "OK"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 1, "healthy": 1, "degraded": 0},
        sync_stats={"oldest_pending": fleet_svc.utcnow() - timedelta(seconds=0.2), "pending_streams": 2},
    )
    light_sync = light["axes"]["sync_health"]
    assert light_sync["pending_outbox"] is None
    assert light_sync["pending_streams"] == 2
    assert light_sync["pending_bytes"] == 2048
    assert 0 <= light_sync["oldest_pending_s"] < 5
    light_row = {"sync_state": "UP_TO_DATE", "health_summary_json": {"axes": light["axes"]}}
    assert fleet_svc._fleet_sync_progress(light_row) == "TRANSMITTING"
    assert fleet_svc._fleet_sync_state(light_row) == "CATCHING_UP"

    delayed = await _heartbeat_payload(
        monkeypatch,
        runtime=[{"role": "acquisition", "health": "OK"}, {"role": "ingestion", "health": "OK"}],
        conn_stats={"total": 1, "healthy": 1, "degraded": 0},
        sync_stats={"oldest_pending": fleet_svc.utcnow() - timedelta(seconds=20), "pending_streams": 1},
    )
    delayed_sync = delayed["axes"]["sync_health"]
    assert delayed_sync["pending_outbox"] is None
    assert delayed_sync["pending_streams"] == 1
    assert delayed_sync["oldest_pending_s"] >= 19
    delayed_row = {"sync_state": "UP_TO_DATE", "health_summary_json": {"axes": delayed["axes"]}}
    assert fleet_svc._fleet_sync_progress(delayed_row) == "CATCHING_UP"
    assert fleet_svc._fleet_sync_state(delayed_row) == "CATCHING_UP"


@pytest.mark.asyncio
async def test_r20_historical_replay_does_not_trigger_central_managed_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock, Mock

    from factorix.modules import recording_policy

    tenant, edge, origin_tenant, source, mapped, inbox_id, generation = (uuid4() for _ in range(7))
    now = datetime.now(timezone.utc)
    row = {"id": inbox_id, "tenant_id": tenant, "origin_installation_id": edge,
           "origin_tenant_id": origin_tenant, "stream_kind": "signal_operational", "stream_generation": generation,
           "seq": 1, "source_kind": "signal", "origin_source_id": source, "source_epoch": 1, "policy_revision": 1,
           "payload_json": {"value": 15.5, "data_type": "float64", "event_time": now.isoformat()},
           "event_key": "history-replay", "content_hash": "fixture", "state": "RECEIVED", "received_at": now}
    session = SimpleNamespace(commit=AsyncMock())
    read_all = AsyncMock(
        side_effect=lambda _s, sql, params: _legacy_peer_rows(params)
        if "peer_trust" in sql and "live_transport" in sql
        else ([row] if "state = 'RECEIVED'" in sql else [])
    )
    write = AsyncMock(return_value=SimpleNamespace(succeeded_ids=[str(inbox_id)], failures=[]))
    evaluator = Mock()
    monkeypatch.setattr(recording_policy, "DefaultRecordingPolicyEvaluator", evaluator)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(tdengine_dsn="configured"))
    monkeypatch.setattr(delivery, "fetch_all", read_all)
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=lambda _s, sql, _p: ({"center_id": mapped, "project_exists": True, "accessible": True, "status": "ACTIVE", "mapped_resource_id": None, "retired": False} if "FROM replica_identity_map" in sql else None)))
    monkeypatch.setattr(delivery, "execute", AsyncMock())

    result = await delivery.run_center_materializer_cycle(session, td_client=SimpleNamespace(write_replica_records=write))
    assert result["applied"] == 1
    write.assert_awaited_once()
    assert write.await_args.args[1][0]["event_key"] == "history-replay"
    evaluator.assert_not_called()
    assert not any("FROM storage_bindings" in call.args[1] for call in read_all.await_args_list)


def test_ingestion_retry_classifier_understands_wrapped_postgres_errors() -> None:
    import asyncpg
    from sqlalchemy.exc import DBAPIError

    from factorix.application.ingestion.pg_store import PgIngestionStore

    wrapped = DBAPIError(None, None, asyncpg.ConnectionDoesNotExistError(), False)
    assert PgIngestionStore.is_retryable_pg_error(wrapped)
    wrapped = DBAPIError(None, None, asyncpg.UniqueViolationError(), False)
    assert not PgIngestionStore.is_retryable_pg_error(wrapped)


@pytest.mark.asyncio
@pytest.mark.parametrize('transient', [True, False])
async def test_capture_does_not_claim_gap_was_committed_on_failure(monkeypatch, transient) -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    import asyncpg

    from factorix.application.replication import capture
    from factorix.platform import db

    session = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    @asynccontextmanager
    async def open_session():
        yield session

    failure = asyncpg.ConnectionDoesNotExistError() if transient else ValueError('fixture')
    write_gap = AsyncMock(side_effect=RuntimeError('gap write fixture'))
    monkeypatch.setattr(db, 'session_factory', lambda: open_session)
    monkeypatch.setattr(capture, 'fetch_one', AsyncMock(return_value={'id': uuid4()}))
    monkeypatch.setattr(capture, 'get_profile', AsyncMock(return_value={'installation_id': uuid4()}))
    monkeypatch.setattr(capture, 'capture_records', AsyncMock(side_effect=failure))
    monkeypatch.setattr(capture, 'execute', write_gap)
    expected = type(failure) if transient else capture.CaptureGapUnpersistedError
    with pytest.raises(expected) as caught:
        await capture.capture_ingestion_batch_safely(uuid4(), [], [{'signal_id': uuid4(), 'event_uid': 'sample'}])
    session.commit.assert_not_awaited()
    assert session.rollback.await_count == (1 if transient else 2)
    if transient:
        assert caught.value is failure
        write_gap.assert_not_awaited()
    else:
        write_gap.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("custom", [False, True])
async def test_managed_redelivery_uses_schema_specific_identity(custom: bool) -> None:
    from unittest.mock import AsyncMock

    from factorix.application.ingestion.persist import _PersistStage

    now = datetime.now(timezone.utc)
    uid_col = "source_event_uid" if custom else "event_uid"
    ts_col = "recorded_at" if custom else "ts"
    target = SimpleNamespace(dataset_id=uuid4(), series_key="test", td_database="fixture_db", td_subtable="fixture_series",
                             user_columns=[ts_col, uid_col, "reading"] if custom else (), field_key="reading", value_type="float64")
    obs = SimpleNamespace(event_uid="fixture-event", data_epoch=2, acquired_at=now)
    query = AsyncMock(return_value=[{uid_col: obs.event_uid, ts_col: now, "data_epoch": 2, "reading": 12.5}])
    committed = []
    await _PersistStage._recover_managed_redelivery(SimpleNamespace(td=SimpleNamespace(query_rows=query)),
                                                     [(obs, "GOOD", None, [target])], {obs.event_uid}, committed)
    assert f"`{uid_col}`" in query.await_args.args[0]
    assert [(w.event_uid, w.value, w.ts, w.data_epoch) for w in committed] == [(obs.event_uid, 12.5, now, 2)]


@pytest.mark.asyncio
async def test_formula_latest_uses_older_success_when_newest_td_write_fails() -> None:
    from unittest.mock import AsyncMock

    from factorix.application.ingestion.formulas import _FormulaStage

    tenant, signal, output, formula, resource = (uuid4() for _ in range(5))
    now = datetime.now(timezone.utc)
    config = {"formula_id": formula, "output_id": output, "expression_source": "x * 2", "revision": 1,
              "resource_id": resource, "data_type": "float64"}
    catalog = SimpleNamespace(active_epoch=1, formula_inputs={signal}, formulas_by_dep={signal: [config]},
                              formula_aliases={formula: [{"dependency_signal_id": signal, "variable_alias": "x"}]})
    async def write(_tenant, rows, **_kwargs):
        assert [row["value"] for row in rows] == [20.0, 40.0]
        return {rows[0]["event_uid"]}, {rows[1]["event_uid"]: object()}, False
    worker = SimpleNamespace(_live_cache={}, _formula_ast_cache={}, shadow_pg=False, _write_td_with_retry=write,
                             pg=SimpleNamespace(fetch_latest_values=AsyncMock(return_value={})), _retry_pg_op=lambda call: call())
    triggers = [SimpleNamespace(obs=SimpleNamespace(signal_id=signal, event_uid=f"trigger-{i}", data_epoch=1,
                                                    source_sequence=i, value=10.0 * i),
                                event_time=now + timedelta(seconds=i), received_time=now + timedelta(seconds=i), norm_quality="GOOD")
                for i in (1, 2)]
    records, outputs, latest, shadow, stopped = await _FormulaStage._evaluate_formulas(worker, tenant, catalog, triggers, {})
    assert not stopped and not shadow
    assert [row["value"] for row in records] == [20.0]
    assert [row["value"] for row in outputs] == [20.0]
    assert latest[output]["event_uid"] == records[0]["event_uid"]


@pytest.mark.asyncio
async def test_r25_checkpoint_response_preserves_catalog_and_scopes_telemetry(monkeypatch) -> None:
    from factorix.application.replication import catalog_import

    tenant_id, origin_id, generation = uuid4(), uuid4(), uuid4()
    session = object()
    peer = {"tenant_id": tenant_id, "origin_installation_id": origin_id}

    async def catalog_row(db, sql, params):
        assert db is session and "replica_catalog_state" in sql
        assert params == {"tid": tenant_id, "oiid": origin_id}
        return {"applied_revision": 3, "high_water_seq": 4, "manifest_checksum": "manifest"}

    async def telemetry_rows(db, sql, params):
        assert db is session and "replication_checkpoints" in sql
        assert "WHERE tenant_id = :tid AND peer_installation_id = :oiid" in sql
        assert params == {"tid": tenant_id, "oiid": origin_id}
        return [{"stream_kind": "signal_operational", "stream_generation": generation,
                 "contiguous_received": 6, "contiguous_applied": 2, "applied_ranges_json": [[4, 5]]}]

    monkeypatch.setattr(catalog_import, "fetch_one", catalog_row)
    monkeypatch.setattr(catalog_import, "fetch_all", telemetry_rows)
    assert await catalog_import.get_checkpoints(session, peer=peer) == {
        "origin_installation_id": str(origin_id),
        "catalog": {"applied_revision": 3, "high_water_seq": 4, "manifest_checksum": "manifest", "last_applied_at": None},
        "checkpoints": [{"stream_kind": "signal_operational", "stream_generation": str(generation),
                         "contiguous_received": 6, "contiguous_applied": 2, "applied_ranges": [[4, 5]]}],
    }


@pytest.mark.parametrize(('expected', 'actual', 'missing'), [
    ([[1, 5]], [[1, 2], [4, 4]], [[3, 3], [5, 5]]),
    ([[1, 10**9]], [[2, 10**9 - 1]], [[1, 1], [10**9, 10**9]]),
    ([[1, 2], [5, 5]], [[1, 2], [5, 5]], []),
    ([[1, 2], [5, 6]], [[2, 5]], [[1, 1], [6, 6]]),
])
def test_r25_sparse_checkpoint_difference(expected, actual, missing) -> None:
    assert delivery._subtract_intervals(expected, actual) == missing


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['legacy', 'malformed', 'equal', 'regression', 'reset', 'pruned', 'no_evidence', 'reset_race', 'quota', 'lost_peer'])
async def test_r25_checkpoint_reconciliation(monkeypatch, case) -> None:
    from unittest.mock import AsyncMock

    tenant, origin, center, trust_id, outbox_id = (uuid4() for _ in range(5))
    generation = delivery.default_stream_generation(trust_id, 'signal_operational')
    other_generation = delivery.default_stream_generation(uuid4(), 'signal_operational')
    old_epoch = case in {'legacy', 'malformed', 'equal', 'regression'}
    monkeypatch.setattr(delivery, 'sync_quota_bytes', lambda: 16 if case == 'quota' else 17)
    remote = False
    session = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(delivery, 'get_profile', AsyncMock(return_value={'installation_id': origin, 'role': 'EDGE'}))
    monkeypatch.setattr(delivery, 'flush_pending_epoch_transitions', AsyncMock(return_value=0))
    monkeypatch.setattr(delivery, 'get_settings', lambda: SimpleNamespace(data_key='fixture'))
    monkeypatch.setattr(delivery, 'decrypt_secret', lambda *_: 'fixture-token')
    checkpoint = {'stream_kind': 'signal_operational', 'stream_generation': str(generation),
                  'contiguous_applied': 2, 'applied_ranges': [[4, 4]] if case != 'equal' else [[5, 5]]}
    if case == 'malformed':
        checkpoint['applied_ranges'] = [[False, 5]]
    body = {'catalog': {}} if case == 'legacy' else {'checkpoints': [checkpoint]}
    async def peer_json(*args, **kwargs):
        nonlocal remote
        remote = True
        return 200, body, None

    monkeypatch.setattr(delivery, 'fetch_peer_json', peer_json)
    gap_params, inspected = [], []

    async def one(_, sql, args):
        if 'FROM peer_trust' in sql:
            if case == 'lost_peer' and remote:
                return None
            return {'id': trust_id, 'tenant_id': tenant, 'peer_installation_id': center,
                    'encrypted_token': b'fixture', 'peer_endpoint': 'https://center.test', 'peer_tls_fingerprint': 'fixture'}
        if 'FROM replication_epoch_transitions' in sql:
            return None
        if 'FROM telemetry_generations' in sql:
            return {'active_epoch': 1 if old_epoch else 3 if case == 'reset_race' and remote else 2,
                    'lifecycle_state': 'ACTIVE'}
        if 'COUNT(*)' in sql:
            assert 'source_epoch = :epoch' in sql
            inspected.append((args['lo'], args['hi'], args['epoch']))
            return {'present': int(args['lo'] == 5 and case != 'pruned')}
        if 'INSERT INTO replication_gap_ranges' in sql:
            assert args['ptid'] == trust_id and args['generation'] == generation
            gap_params.append(args)
            return {'id': uuid4()}
        pytest.fail(sql)

    async def all_rows(_, sql, args):
        if 'FROM replication_applied_coverage' in sql:
            assert not remote and args['ptid'] == trust_id and args['tid'] == tenant
            assert args['epoch'] == (1 if old_epoch else 2)
            if old_epoch or case == 'no_evidence':
                return []
            return [{**checkpoint, 'stream_generation': generation, 'ranges': [[3, 5]]}]
        if 'FROM replication_checkpoints' in sql:
            assert old_epoch and args['pid'] == center
            return [{**checkpoint, 'stream_generation': gen,
                     'contiguous_applied': 2 if case == 'equal' else 5,
                     'applied_ranges_json': [[5, 5]] if case == 'equal' else []}
                    for gen in (generation, other_generation)]
        if 'SELECT id, source_id, seq,' in sql:
            assert 'source_epoch = :epoch' in sql and 'updated_at <= :snapshot_at' in sql
            assert args['lo'] == args['hi']
            return [{'id': outbox_id, 'source_id': uuid4(), 'seq': 5, 'bytes': 17}] if args['lo'] == 5 and case != 'pruned' else []
        if 'UPDATE replication_outbox' in sql:
            assert args['ids'] == [outbox_id]
            return [{'bytes': 17}]
        pytest.fail(sql)

    execute = AsyncMock()
    monkeypatch.setattr(delivery, 'fetch_one', one)
    monkeypatch.setattr(delivery, 'fetch_all', all_rows)
    monkeypatch.setattr(delivery, 'execute', execute)
    result = await delivery.reconcile_checkpoints_with_center(session)
    if case in {'legacy', 'malformed', 'equal', 'no_evidence', 'reset_race', 'lost_peer'}:
        assert result == dict(streams_checked=int(case == 'equal'), requeued=0, gaps_recorded=0)
        assert not inspected and not gap_params
        execute.assert_not_awaited()
    else:
        assert result == dict(streams_checked=1, requeued=int(case not in {'pruned', 'quota'}), gaps_recorded=1)
        epoch = 1 if case == 'regression' else 2
        assert inspected == [(3, 3, epoch), (5, 5, epoch)]
        assert [p['count'] for p in gap_params] == [2 if case == 'pruned' else 1]
        if case in {'pruned', 'quota'}:
            execute.assert_not_awaited()
        else:
            assert execute.await_args.args[2] == {'ptid': trust_id, 'size': 17}


@pytest.mark.parametrize("pending_bytes", [0, 1, 650, None])
def test_unknown_pending_count_does_not_infer_backlog_from_bytes(pending_bytes):
    from factorix.application.fleet.service import _fleet_sync_progress, _fleet_sync_state

    sync = {"pending_bytes": pending_bytes, "pending_outbox": None, "oldest_pending_s": 0.2}
    row = {"sync_state": "UP_TO_DATE", "health_summary_json": {"axes": {"sync_health": sync}}}
    assert _fleet_sync_progress(row) == "TRANSMITTING"
    assert _fleet_sync_state(row) == "CATCHING_UP"
    assert sync["pending_outbox"] is None
    sync["oldest_pending_s"] = None
    assert _fleet_sync_progress(row) == "UNKNOWN"
    assert _fleet_sync_state(row) == "UNKNOWN"
    sync["oldest_pending_s"] = 12.1
    assert _fleet_sync_progress(row) == "CATCHING_UP"
    assert _fleet_sync_state(row) == "CATCHING_UP"
    sync["oldest_pending_s"] = 0.2
    assert _fleet_sync_progress(row) == "TRANSMITTING"
    assert _fleet_sync_state(row) == "CATCHING_UP"
    sync["pending_outbox"] = 501
    assert _fleet_sync_progress(row) == "CATCHING_UP"
    assert _fleet_sync_state(row) == "CATCHING_UP"
    row["desired_paused"] = True
    assert _fleet_sync_progress(row) == "PAUSED"
    assert _fleet_sync_state(row) == "PAUSED"


def _service_progress(row):
    return fleet_svc._fleet_sync_progress(row)


def _service_state(row):
    return fleet_svc._fleet_sync_state(row)


def _fallback_progress(row):
    return adapters._fallback_fleet_sync_progress(row)


def _fallback_state(row):
    return adapters._fallback_fleet_sync_state(row)


@pytest.mark.parametrize("progress_fn,state_fn", [
    (_service_progress, _service_state),
    (_fallback_progress, _fallback_state),
])
def test_fleet_progress_distinguishes_empty_light_delayed_unknown_and_terminal(progress_fn, state_fn):
    def row(sync: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
        base = {
            "sync_state": "UP_TO_DATE",
            "enrollment_state": "CONFIRMED",
            "link_status": "ONLINE",
            "health_summary_json": {"axes": {"sync_health": sync or {}}},
        }
        base.update(overrides)
        return base

    empty = row({"pending_outbox": 0, "pending_streams": 0, "pending_bytes": 0})
    assert progress_fn(empty) == "EMPTY"
    assert state_fn(empty) == "UP_TO_DATE"
    assert progress_fn(row({"pending_streams": 0})) == "EMPTY"
    assert progress_fn(row({"pending_outbox": 0})) == "EMPTY"

    for mixed in ({"pending_streams": 0, "pending_outbox": 1},
                  {"pending_outbox": 0, "pending_streams": 1}, {"pending_outbox": 0, "oldest_pending_s": 0}):
        assert progress_fn(row(mixed)) == "TRANSMITTING"
        assert state_fn(row(mixed)) == "CATCHING_UP"
    assert state_fn({**empty, "link_status": "OFFLINE"}) == "UNKNOWN"
    assert state_fn({**empty, "desired_policy_revision": 2, "applied_policy_revision": 1}) == "CATCHING_UP"
    assert state_fn({**empty, "center_pending": True}) == "CATCHING_UP"
    for state in ("BLOCKED", "DEGRADED"):
        assert state_fn(row({"pending_streams": 1}, sync_state=state)) == state

    # Bytes alone never prove empty, light, or delayed delivery.
    for pending_bytes in (0, 1, 650, None):
        unknown = row({"pending_bytes": pending_bytes})
        assert progress_fn(unknown) == "UNKNOWN"
        assert state_fn(unknown) == "UNKNOWN"
    assert progress_fn(row({})) == "UNKNOWN"
    assert state_fn({"sync_state": "UP_TO_DATE", "health_summary_json": None}) == "UNKNOWN"
    assert progress_fn(row(health_summary_json='{"axes":{"sync_health":{"pending_bytes":0}}}')) == "UNKNOWN"

    # Small fresh queues transmit normally regardless of byte size.
    for sync in (
        {"oldest_pending_s": 0.2},
        {"oldest_pending_s": 12.0},
        {"pending_outbox": 1, "oldest_pending_s": 0.2},
        {"pending_outbox": 500, "oldest_pending_s": 0.2},
        {"pending_streams": 2, "oldest_pending_s": 0.2},
        {"pending_streams": 1},
    ):
        light = row(sync)
        assert progress_fn(light) == "TRANSMITTING"
        assert state_fn(light) == "CATCHING_UP"

    delayed = row({"oldest_pending_s": 12.1})
    assert progress_fn(delayed) == "CATCHING_UP"
    assert state_fn(delayed) == "CATCHING_UP"
    assert progress_fn(row({"pending_outbox": 501})) == "CATCHING_UP"
    # Age increases then clears immediately when the measured head age drops.
    delayed["health_summary_json"] = {"axes": {"sync_health": {"oldest_pending_s": 0.2}}}
    assert progress_fn(delayed) == "TRANSMITTING"
    assert state_fn(delayed) == "CATCHING_UP"

    # Paused/revoked stay explicit and are never masked by delayed/unknown health.
    for paused_row in (row({"oldest_pending_s": 30, "pending_outbox": 999}, desired_paused=True), row({}, desired_paused=True)):
        assert progress_fn(paused_row) == "PAUSED"
        assert state_fn(paused_row) == "PAUSED"
    for revoked_row in (
        row({"oldest_pending_s": 30}, enrollment_state="REVOKED"),
        row({"pending_outbox": 999}, link_status="REVOKED"),
        row({}, revoked_at=datetime.now(timezone.utc)),
    ):
        assert progress_fn(revoked_row) == "REVOKED"
        assert state_fn(revoked_row) == "REVOKED"

    # Booleans and negative values are not queue measurements.
    assert progress_fn(row({"pending_outbox": True, "pending_streams": True, "oldest_pending_s": True})) == "UNKNOWN"
    assert progress_fn(row({"oldest_pending_s": -1})) == "UNKNOWN"


@pytest.mark.parametrize("changes,expected", [
    ({"center_pending": True}, False),
    ({"center_pending": True, "center_delayed": True}, True),
    ({"sync_state": "INITIAL_SYNC"}, True),
    ({"desired_policy_revision": 4, "applied_policy_revision": 3}, True),
    ({"desired_paused": True, "center_delayed": True}, False),
    ({"enrollment_state": "REVOKED", "center_delayed": True}, False),
    ({"link_status": "OFFLINE"}, True),
])
def test_fleet_summary_distinguishes_active_and_late_work(changes, expected):
    from factorix.application.fleet.progress import counts_as_catching_up, fleet_sync_progress, fleet_sync_state

    row = {"link_status": "ONLINE", "sync_state": "UP_TO_DATE",
           "health_summary_json": {"axes": {"sync_health": {"pending_outbox": 500, "oldest_pending_s": 12}}},
           **changes}
    effective = {**row, "sync_state": fleet_sync_state(row), "sync_progress": fleet_sync_progress(row)}
    assert counts_as_catching_up(effective) is expected


def test_fleet_sync_progress_helpers_are_shared_without_import_cycle():
    from factorix.application.fleet import progress as fleet_progress

    assert fleet_svc._fleet_sync_progress is fleet_progress.fleet_sync_progress
    assert fleet_svc._fleet_sync_state is fleet_progress.fleet_sync_state
    assert adapters._fallback_fleet_sync_progress is fleet_progress.fleet_sync_progress
    assert adapters._fallback_fleet_sync_state is fleet_progress.fleet_sync_state


def test_adapter_fallback_parses_json_health_summary_progress():
    delayed = {"sync_state": "UP_TO_DATE", "health_summary_json": '{"axes":{"sync_health":{"pending_outbox":600}}}'}
    assert adapters._fallback_fleet_sync_progress(delayed) == "CATCHING_UP"
    assert adapters._fallback_fleet_sync_state(delayed) == "CATCHING_UP"
    unknown = {"sync_state": "UP_TO_DATE", "health_summary_json": '{"axes":{"sync_health":{"pending_bytes":0}}}'}
    assert adapters._fallback_fleet_sync_progress(unknown) == "UNKNOWN"
    assert adapters._fallback_fleet_sync_state(unknown) == "UNKNOWN"


@pytest.mark.asyncio
async def test_center_fleet_overview_exposes_derived_sync_progress(monkeypatch):
    tid = uuid4()
    now = datetime.now(timezone.utc)
    base = {"origin_installation_id": uuid4(), "link_status": "ONLINE", "runtime_health": "HEALTHY",
            "desired_paused": False, "last_seen_at": now, "last_successful_sync_at": now}
    edge_rows = [
        {**base, "id": uuid4(), "label": "Empty", "sync_state": "UP_TO_DATE",
         "health_summary_json": {"axes": {"sync_health": {"pending_outbox": 0, "pending_streams": 0}}}},
        {**base, "id": uuid4(), "label": "Light", "sync_state": "UP_TO_DATE",
         "health_summary_json": {"axes": {"sync_health": {"pending_bytes": 650, "pending_streams": 1, "oldest_pending_s": 0.2}}}},
        {**base, "id": uuid4(), "label": "Unknown", "sync_state": "UP_TO_DATE",
         "health_summary_json": {"axes": {"sync_health": {"pending_bytes": 0}}}},
        {**base, "id": uuid4(), "label": "Delayed", "sync_state": "UP_TO_DATE",
         "health_summary_json": '{"axes":{"sync_health":{"pending_outbox":600}}}'},
        {**base, "id": uuid4(), "label": "Paused", "sync_state": "PAUSED", "desired_paused": True, "health_summary_json": None},
    ]

    async def fake_safe_all(_s, sql, _p):
        assert "health_summary_json" in sql
        return edge_rows

    async def fake_safe_one(_s, _sql, _p):
        return {"cnt": 0}

    monkeypatch.setattr(adapters, "_safe_all", fake_safe_all)
    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)
    result = await adapters.center_fleet_overview(SimpleNamespace(), tid)
    by_label = {edge["label"]: edge for edge in result["edges"]}
    assert by_label["Empty"]["sync_progress"] == "EMPTY" and by_label["Empty"]["sync_state"] == "UP_TO_DATE"
    assert by_label["Light"]["sync_progress"] == "TRANSMITTING"
    assert by_label["Unknown"]["sync_progress"] == "UNKNOWN" and by_label["Unknown"]["sync_state"] == "UNKNOWN"
    assert by_label["Delayed"]["sync_progress"] == "CATCHING_UP" and by_label["Delayed"]["sync_state"] == "CATCHING_UP"
    assert by_label["Paused"]["sync_progress"] == "PAUSED" and by_label["Paused"]["sync_state"] == "PAUSED"
    # Only the delayed queue is catching up. A small in-flight batch retains
    # the legacy per-edge state but must not raise a dashboard warning.
    assert by_label["Light"]["sync_state"] == "CATCHING_UP"
    assert result["catching_up"] == 1
    assert result["unknown_progress"] == 1
    assert result["transmitting"] == 1


@pytest.mark.asyncio
async def test_list_fleet_edges_serializes_sync_progress_without_false_zero(monkeypatch):
    from unittest.mock import AsyncMock

    now = datetime.now(timezone.utc)
    base = {
        "origin_tenant_id": uuid4(), "peer_endpoint": "https://edge.example.invalid", "tls_fingerprint": "fixture",
        "software_version": "2.0.0-edge", "protocol_min": 1, "protocol_max": 1, "link_status": "ONLINE",
        "runtime_health": "HEALTHY", "desired_paused": False,
        "desired_policy_revision": 1, "applied_policy_revision": 0, "last_seen_at": now,
        "last_successful_sync_at": now, "version": 1, "mount_status": "UNBOUND", "mount_alias": None,
        "center_parent_id": None, "origin_root_id": None, "catalog_revision": 0, "created_at": now,
        "updated_at": now, "revoked_at": None, "enrollment_state": "CONFIRMED",
    }
    rows = [
        {**base, "id": uuid4(), "origin_installation_id": uuid4(), "label": "Light", "sync_state": "UP_TO_DATE",
         "health_summary_json": {"axes": {"sync_health": {"pending_bytes": 650, "oldest_pending_s": 0.2}}}},
        {**base, "id": uuid4(), "origin_installation_id": uuid4(), "label": "Unknown", "sync_state": "UP_TO_DATE",
         "health_summary_json": {"axes": {"sync_health": {"pending_bytes": 0}}}},
    ]
    monkeypatch.setattr(fleet_svc, "fetch_all", AsyncMock(return_value=rows))
    res = await fleet_svc.list_fleet_edges(SimpleNamespace(execute=AsyncMock()), tenant_id=uuid4())
    by_label = {item["label"]: item for item in res["items"]}
    assert by_label["Light"]["sync_progress"] == "TRANSMITTING"
    assert by_label["Light"]["sync_state"] == "CATCHING_UP"
    assert by_label["Unknown"]["sync_progress"] == "UNKNOWN"
    assert by_label["Unknown"]["sync_state"] == "UNKNOWN"
    assert res["summary"]["transmitting"] == 1
    assert res["summary"]["unknown_progress"] == 1
    # An unapplied policy is still outstanding even with a light transport.
    assert res["summary"]["catching_up"] == 1
    rows[0]["applied_policy_revision"] = rows[0]["desired_policy_revision"]
    current = await fleet_svc.list_fleet_edges(SimpleNamespace(execute=AsyncMock()), tenant_id=uuid4())
    assert current["summary"]["transmitting"] == 1
    assert current["summary"]["catching_up"] == 0


@pytest.mark.asyncio
async def test_ack_batch_counts_only_actual_guarded_transitions(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.application.replication import delivery
    tid, ptid, peer, first, second, gen = (uuid4() for _ in range(6))
    rows = [{"id":ident,"stream_kind":"latest_signal","stream_generation":gen,"seq":i,"event_key":str(i)} for i,ident in enumerate((first,second),1)]
    actual = {**rows[0],"source_epoch":1}
    fetch = AsyncMock(side_effect=[rows,list(reversed(rows)),[actual]])
    monkeypatch.setattr(delivery,"fetch_all",fetch)
    monkeypatch.setattr(delivery,"_is_postgres",lambda _:True)
    monkeypatch.setattr(delivery,"_sync_tx",AsyncMock())
    monkeypatch.setattr(delivery,"fetch_peer_json",AsyncMock(return_value=(200,{"statuses":[{"stream_kind":"latest_signal","event_key":key,"status":"APPLIED"} for key in ("1","1","2","other")]},"fixture")))
    order = []
    coverage = AsyncMock(side_effect=lambda *a, **kw: order.append("checkpoint"))
    bytes_done = AsyncMock(side_effect=lambda *a, **kw: order.append("peer"))
    monkeypatch.setattr(delivery,"_record_edge_applied_checkpoints",coverage)
    monkeypatch.setattr(delivery,"_decrement_pending_bytes",bytes_done)
    session = SimpleNamespace(commit=AsyncMock())
    trust = {"peer_installation_id":peer,"peer_endpoint":"https://center.example.invalid","peer_tls_fingerprint":"fixture"}
    assert await delivery._poll_edge_receipts(session,trust,tid,ptid,"fixture") == 1
    params = fetch.await_args.args[2]
    assert set(params["ids"]) == {first,second}
    assert params["tid"] == tid and params["ptid"] == ptid
    assert coverage.await_args.kwargs["acked_rows"] == [actual]
    assert bytes_done.await_args.args[2] == [first]
    assert order == ["peer", "checkpoint"]


@pytest.mark.asyncio
async def test_materializer_two_origins_500_signals_batched(monkeypatch):
    from unittest.mock import AsyncMock
    tenant = uuid4()
    now = datetime.now(timezone.utc)
    rows = []
    mapping = {}
    for edge in range(2):
        origin, otid, generation = uuid4(), uuid4(), uuid4()
        for seq in range(1,501):
            source, mapped = uuid4(), uuid4()
            mapping[source] = mapped
            rows.append({"id":uuid4(),"tenant_id":tenant,"origin_installation_id":origin,"origin_tenant_id":otid,"stream_kind":"latest_signal","stream_generation":generation,"seq":seq,"source_kind":"signal","origin_source_id":source,"source_epoch":1,"policy_revision":1,"payload_json":{"value":seq,"event_time":now.isoformat(),"quality":"GOOD"},"received_at":now})
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    async def read_all(_s,sql,params):
        if "peer_trust" in sql and "live_transport" in sql: return _legacy_peer_rows(params)
        if "ROW_NUMBER()" in sql: return rows
        if "FROM replication_inbox" in sql and "id = ANY" in sql:
            ids = set(params["ids"])
            return [row for row in rows if row["id"] in ids]
        if "LEFT JOIN replica_identity_map" in sql:
            return [{"tid":tid,"oiid":oiid,"otid":otid,"source_kind":kind,"oid":oid,"center_id":mapping[oid],
                     "project_exists": True, "accessible": True, "status": "ACTIVE", "mapped_resource_id": None, "retired": False}
                    for tid,oiid,otid,kind,oid in zip(params["tids"],params["oiids"],params["otids"],params["kinds"],params["oids"],strict=True)]
        return []
    monkeypatch.setattr(delivery,"_is_postgres",lambda _:True)
    monkeypatch.setattr(delivery,"get_profile",AsyncMock(return_value={"role":"CENTER"}))
    monkeypatch.setattr(delivery,"get_settings",lambda:SimpleNamespace(tdengine_dsn=""))
    monkeypatch.setattr(delivery,"fetch_all",read_all)
    monkeypatch.setattr(delivery,"fetch_one",AsyncMock(return_value=None))
    write = AsyncMock()
    monkeypatch.setattr(delivery,"execute",write)
    result=await delivery.run_center_materializer_cycle(session)
    batches=[call.args for call in session.execute.await_args_list if len(call.args)==2 and isinstance(call.args[1],list)]
    latest_batches=[call for call in batches if "INSERT INTO replica_latest" in getattr(call[0],"text","")]
    assert result["applied"]==1000
    assert len(batches)==4 and sorted(len(batch[1]) for batch in batches)==[500,500,500,500]
    assert len(latest_batches)==2 and all(len(batch[1])==500 for batch in latest_batches)
    assert {item["msid"] for batch in latest_batches for item in batch[1]}==set(mapping.values())
    assert all(len({item["oiid"] for item in batch[1]})==1 for batch in latest_batches)
    assert len({batch[1][0]["oiid"] for batch in latest_batches})==2
    assert len([call for call in write.await_args_list if "UPDATE replication_inbox" in call.args[1]])==2



def _batch_fixture_rows(pad: int, last_extra: int = 0) -> list[dict[str, Any]]:
    rows = []
    for i in range(10):
        payload = {
            "protocol_version": 1,
            "event_time": "2026-12-18T10:00:00+00:00",
            "quality": "GOOD",
            "value": float(i),
            "data_type": "float64",
            "pad": "x" * (pad + (last_extra if i == 9 else 0)),
        }
        rows.append(
            {
                "stream_kind": "signal_operational",
                "stream_generation": uuid4(),
                "seq": i + 1,
                "source_kind": "signal",
                "source_id": uuid4(),
                "source_epoch": 1,
                "event_key": f"batch-boundary-{i}",
                "metadata_revision": 1,
                "policy_revision": 1,
                "payload_json": payload,
                "content_hash": catalog_export.canonical_hash(payload),
            }
        )
    return rows


def _wire_batch_bytes(chunk: list[dict[str, Any]]) -> int:
    body = {"batch_id": "00000000-0000-0000-0000-000000000000", "events": [c["wire"] for c in chunk]}
    return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def test_batch_packing_enforces_exact_wire_byte_bound() -> None:
    base_batches, base_oversized = delivery._pack_bounded_batches(_batch_fixture_rows(0))
    assert len(base_batches) == 1 and not base_oversized
    needed = delivery.MAX_BATCH_BYTES - _wire_batch_bytes(base_batches[0])
    each, extra = divmod(needed, 10)
    assert each > 0

    exact_batches, exact_oversized = delivery._pack_bounded_batches(_batch_fixture_rows(each, extra))
    assert not exact_oversized and len(exact_batches) == 1
    assert _wire_batch_bytes(exact_batches[0]) == delivery.MAX_BATCH_BYTES

    over_batches, over_oversized = delivery._pack_bounded_batches(_batch_fixture_rows(each, extra + 1))
    assert not over_oversized and len(over_batches) == 2
    assert max(_wire_batch_bytes(chunk) for chunk in over_batches) <= delivery.MAX_BATCH_BYTES


@pytest.mark.asyncio
async def test_ingest_replication_batch_rejects_wire_body_over_1mib() -> None:
    now = "2026-12-18T10:00:00+00:00"
    events = []
    for i in range(5):
        payload = {
            "protocol_version": 1,
            "event_time": now,
            "quality": "GOOD",
            "value": float(i),
            "data_type": "float64",
            "pad": "x" * 220_000,
        }
        events.append(
            {
                "stream_kind": "signal_operational",
                "stream_generation": str(uuid4()),
                "seq": i + 1,
                "source_kind": "signal",
                "origin_source_id": str(uuid4()),
                "source_epoch": 1,
                "event_key": f"ingest-boundary-{i}",
                "metadata_revision": 1,
                "policy_revision": 1,
                "payload": payload,
                "content_hash": catalog_export.canonical_hash(payload),
            }
        )
    body = {"batch_id": str(uuid4()), "events": events}
    assert len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > delivery.MAX_BATCH_BYTES
    peer = {"tenant_id": uuid4(), "origin_installation_id": uuid4(), "origin_tenant_id": uuid4()}
    with pytest.raises(delivery.AppError) as exc:
        await delivery.ingest_replication_batch(SimpleNamespace(), peer=peer, body=body)
    assert (exc.value.status, exc.value.code) == (413, "BATCH_TOO_LARGE")


@pytest.mark.asyncio
@pytest.mark.parametrize("extra, expected", [(0, None), (1, "BATCH_TOO_LARGE")])
async def test_http_replication_bound_counts_whitespace_and_utf8_chunks(extra, expected):
    from factorix.transport.http.routers.replication import _read_replication_batch

    content = '{"fixture":"đ"}'.encode("utf-8")
    padding = b" " * (delivery.MAX_BATCH_BYTES - len(content) + extra)

    async def stream():
        yield content[:13]  # split the multibyte character across ASGI receive chunks
        yield content[13:]
        yield padding

    req = SimpleNamespace(stream=stream)
    if expected:
        with pytest.raises(delivery.AppError) as error:
            await _read_replication_batch(req)
        assert (error.value.status, error.value.code) == (413, expected)
    else:
        assert await _read_replication_batch(req) == {"fixture": "đ"}
