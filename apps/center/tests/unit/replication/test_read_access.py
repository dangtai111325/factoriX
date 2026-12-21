"""Retained Edge data remains subject to current sharing, including old export payloads."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import adapters as A, read_access as R
from factorix.modules import historian_recorded as HR, historian_service as H, storage_bindings as S
from factorix.platform.errors import AppError

TENANT, EDGE, ORIGIN, ID, SOURCE, MACHINE, ROOT = [uuid4() for _ in range(7)]
SOURCE_ROW = {
    "center_id": ID, "origin_id": SOURCE, "origin_installation_id": EDGE, "origin_tenant_id": ORIGIN,
    "kind": "signal", "active": True, "excluded": False, "resource_id": MACHINE,
}
CONTEXT = {
    "origin_installation_id": EDGE, "origin_tenant_id": ORIGIN,
    "resources": {str(MACHINE): ["machine", str(ROOT)], str(ROOT): ["root", None]},
    "export_scope_json": {"mode": "SELECTED", "resource_ids": ["root"]},
}


@pytest.mark.asyncio
async def test_grants_follow_original_ancestors_and_exact_identity(monkeypatch):
    local = uuid4()
    denied = {"selector_kind": "resource", "selector_id": "root", "mode": "LOCAL_ONLY"}
    for ctx, source, ok in [
        (CONTEXT, SOURCE_ROW, True),
        ({**CONTEXT, "origin_tenant_id": uuid4()}, SOURCE_ROW, False),
        ({**CONTEXT, "export_scope_json": {"mode": "SELECTED", "resource_ids": []}}, SOURCE_ROW, False),
        ({**CONTEXT, "export_scope_json": {"denied_signal_ids": [str(SOURCE)]}}, SOURCE_ROW, False),
        ({**CONTEXT, "resources": {}}, SOURCE_ROW, False),
        ({**CONTEXT, "rules_json": [denied]}, SOURCE_ROW, False),
        ({**CONTEXT, "rules_json": [denied, {"selector_kind": "signal", "selector_id": str(SOURCE),
                                            "mode": "LATEST"}]}, SOURCE_ROW, True),
        (CONTEXT, {**SOURCE_ROW, "excluded": True}, False),
        (CONTEXT, {**SOURCE_ROW, "active": False}, False),
        (None, SOURCE_ROW, False),
    ]:
        monkeypatch.setattr(R, "fetch_all", AsyncMock(side_effect=[[source], [ctx] if ctx else []]))
        grants = await R.replica_grants(None, TENANT, [ID, local])
        assert local not in grants
        assert bool(grants[ID]) is ok


@pytest.mark.asyncio
async def test_denied_cached_latest_not_available_to_strict_or_picker(monkeypatch):
    row = {"signal_id": ID, "origin_installation_id": EDGE, "accessible": True, "signal_status": "ACTIVE",
           "definition_unit": "kW", "enrollment_state": "CONFIRMED", "value_json": {"v": 42}}
    monkeypatch.setattr(A, "_safe_all", AsyncMock(return_value=[row]))
    monkeypatch.setattr(A, "replica_grants", AsyncMock(return_value={ID: None}))
    assert not await A.load_replica_latest_states(None, TENANT, [ID])
    row["id"] = ID
    assert not await A.resolve_replica_signals_by_id(None, TENANT, [ID])
    strict, = await A.load_replica_strict_inputs(None, TENANT, [ID])
    assert not strict["authorized"]
    assert all(strict[key] is None for key in ("value", "quality", "observed_at", "unit"))


@pytest.mark.asyncio
async def test_field_removed_from_legacy_specs_and_stored_targets(monkeypatch):
    fields = [{"path": "motor/power"}, {"path": "motor/speed"}]
    source = {**SOURCE_ROW, "kind": "model", "fields_json": fields}
    forbidden = {"selector_kind": "field", "selector_id": str(SOURCE), "field_path": "motor/power", "mode": "LOCAL_ONLY"}
    grant = R._grant(source, {**CONTEXT, "rules_json": [forbidden]})
    assert grant.fields == {"motor/speed"}
    monkeypatch.setattr(A, "replica_grants", AsyncMock(return_value={ID: grant}))
    row = {**source, "id": ID, "spec_json": {"fields": fields}, "safe_spec_json": {"fields": fields}}
    monkeypatch.setattr(A, "_safe_all", AsyncMock(return_value=[row]))
    model = (await A.resolve_replica_models(None, TENANT, [ID]))[str(ID)]
    assert model["fields_json"] == [fields[1]] and "spec_json" not in model and "safe_spec_json" not in model
    monkeypatch.setattr(S, "replica_grants", AsyncMock(return_value={ID: grant}))
    rows = [{"center_id": ID, "model_field_path": f["path"], "canonical_source_id": f"mod:{ID}:{f['path']}",
             "physical_db": "db", "physical_subtable": "daily", "target_column": "v", "object_status": "ACTIVE"}
            for f in fields]
    monkeypatch.setattr(S, "fetch_all", AsyncMock(return_value=rows))
    targets = await S.replica_recorded_targets(None, TENANT, [r["canonical_source_id"] for r in rows])
    assert list(targets) == [f"mod:{ID}:motor/speed"]


@pytest.mark.asyncio
async def test_excluded_history_does_not_read_any_points(monkeypatch):
    now = datetime.now(timezone.utc)
    meta = {"mapped_source_id": ID, "origin_installation_id": EDGE, "provenance": {"effective_mode": "FULL_HISTORY"}}
    monkeypatch.setattr(A, "replica_grants", AsyncMock(return_value={ID: R.ReadGrant(EDGE, "signal")}))
    monkeypatch.setattr(A, "_safe_one", AsyncMock(side_effect=[None, {"policy_excluded": True}]))
    monkeypatch.setattr(A, "_safe_all", AsyncMock(side_effect=AssertionError("must not read")))
    result = await A.query_replica_history(None, TENANT, object(), meta, now, now, 10)
    assert result["coverage"] == "UNAVAILABLE" and not result["points"] and not result["gap_ranges"]


@pytest.mark.asyncio
async def test_old_exports_rechecked_for_lists_and_downloads(monkeypatch):
    local = str(uuid4())
    grant = R.ReadGrant(EDGE, "model", frozenset({"speed"}))
    monkeypatch.setattr(H, "replica_grants", AsyncMock(return_value={ID: grant}))
    for query, allowed in [
        ({"signals": [local]}, True),
        ({"sources": [local, f"mod:{ID}:speed"]}, True),
        ({"sources": [local, f"mod:{ID}:power"]}, False),
        ({"sources": [local], "_result": {"mirrors": [f"mod:{ID}:power"]}}, False),
        ({"sources": ["subtable:db.rep_json"]}, False),
        ({"sources": [f"subtable:db.rep_model_snapshot_json_{ID.hex}"]}, False),
    ]:
        job = {"id": uuid4(), "query_json": query, "csv_text": "saved", "status": "READY"}
        monkeypatch.setattr(H, "fetch_one", AsyncMock(return_value=job))
        monkeypatch.setattr(H, "fetch_all", AsyncMock(return_value=[job]))
        assert bool(await H.list_export_jobs(None, TENANT)) is allowed
        if allowed:
            assert (await H.download_export_csv(None, TENANT, job["id"]))[0] == "saved"
        else:
            with pytest.raises(AppError) as error:
                await H.download_export_csv(None, TENANT, job["id"])
            assert error.value.status == 404


@pytest.mark.asyncio
async def test_old_physical_export_rechecks_mirror_binding(monkeypatch):
    job = {"id": uuid4(), "query_json": {"sources": ["subtable:db.daily:v"]}, "csv_text": "saved"}
    monkeypatch.setattr(H, "fetch_one", AsyncMock(return_value=job))
    monkeypatch.setattr(H, "_tenant_owns_database", AsyncMock(return_value=True))
    monkeypatch.setattr(H, "fetch_all", AsyncMock(return_value=[{"canonical_source_id": f"sig:{ID}", "target_column": "v"}]))
    monkeypatch.setattr(S, "replica_recorded_targets", AsyncMock(return_value={}))
    with pytest.raises(AppError) as error:
        await H.download_export_csv(None, TENANT, job["id"])
    assert error.value.status == 404

@pytest.mark.asyncio
async def test_stored_picker_checks_exact_binding_before_labels(monkeypatch):
    mirror = {"canonical_source_id": f"sig:{ID}", "physical_db": "db", "physical_name": "daily",
              "target_column": "value", "source_origin": "REPLICA"}
    local = {"target_column": "local"}
    monkeypatch.setattr(HR, "fetch_all", AsyncMock(return_value=[mirror, local, {**mirror, "target_column": "old"}]))
    targets = {f"sig:{ID}": [{"database": "db", "subtable": "daily", "column": "value"}]}
    monkeypatch.setattr(S, "replica_recorded_targets", AsyncMock(return_value=targets))
    assert await HR._rows(None, TENANT) == [mirror, local]
    targets.clear()
    assert await HR._rows(None, TENANT) == [local]


def test_inherited_read_grants_never_cross_signal_or_origin_boundaries():
    rows = [{**SOURCE_ROW, "center_id": uuid4(), "origin_id": uuid4()} for _ in range(5)]
    rows[4]["origin_tenant_id"] = uuid4()
    ctx = {**CONTEXT,
           "export_scope_json": {"mode": "ALL", "denied_signal_ids": [str(rows[2]["origin_id"])]},
           "rules_json": [{"selector_kind": "signal", "selector_id": str(rows[1]["origin_id"]), "mode": "LOCAL_ONLY"}]}
    grants = R._evaluate(rows, [ctx])
    assert [bool(grants[r["center_id"]]) for r in rows] == [True, False, False, True, False]
