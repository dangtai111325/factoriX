from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import backfill_preview, delivery
from factorix.application.replication.read_access import ReadGrant
from factorix.modules import history_repository as history
from factorix.platform.errors import AppError


@pytest.mark.parametrize("mode, selector", [
    ("model_recorded", {"model_fields": []}),
    ("model_operational", {"model_ids": [str(uuid4())]}),
    ("model_snapshot", {"model_fields": [{"model_id": str(uuid4()), "field_path": "$.power"}]}),
    ("model_recorded", {"model_fields": [{"model_id": str(uuid4()), "field_path": " "}]}),
    ("signal_operational", {"signal_ids": ["not-a-uuid"]}),
    ("model_snapshot", {"signal_ids": [str(uuid4())]}),
])
def test_invalid_selector_cannot_become_all_sources(mode, selector):
    with pytest.raises(AppError) as exc:
        delivery._backfill_selector(mode, selector)
    assert exc.value.code == "INVALID_BACKFILL_SELECTOR"


@pytest.mark.asyncio
async def test_filtered_preview_uses_exact_paths_and_selected_origin(monkeypatch):
    tenant, origin, model = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    read = AsyncMock(return_value={"rf": start, "rt": start})
    mapped = uuid4()
    source = dict(center_id=mapped, origin_id=model, origin_installation_id=origin, origin_tenant_id=uuid4())
    candidates = AsyncMock(return_value=[source])
    monkeypatch.setattr(backfill_preview, "fetch_all", candidates)
    grants = {mapped: ReadGrant(origin, "model", frozenset({"$.power", "$.unselected"}))}
    monkeypatch.setattr(backfill_preview, "replica_grants", AsyncMock(return_value=grants))
    monkeypatch.setattr(backfill_preview, "fetch_one", read)

    async def preview(origin_id):
        return await delivery.preview_backfill_coverage(
            object(), tenant_id=tenant, origin_installation_id=origin_id, history_mode="model_recorded",
            from_ts=start, to_ts=end, selector={"model_fields": [{"model_id": str(model), "field_path": "$.power"}]},
        )

    with pytest.raises(AppError) as exc:
        await preview(None)
    assert exc.value.code == "INVALID_BACKFILL_ORIGIN"
    result = await preview(origin)
    _, sql, params = read.call_args.args
    import json

    assert "replication_inbox" in sql and "state='APPLIED'" in sql
    assert "h.origin_epoch=p.epoch" in sql and "h.stream_kind=:hm" in sql
    assert candidates.await_args.args[2] == {"tid": tenant, "kind": "model", "oiid": origin}
    assert "jsonb_exists(p.fields, e.payload_json #>> '{source,field_path}')" in sql
    assert json.loads(params["permitted"]) == [{
        "mapped": str(mapped), "origin": str(origin), "otid": str(source["origin_tenant_id"]),
        "source": str(model), "fields": ["$.power"],
    }]
    assert params["hm"] == "model_recorded" and params["fts"] == start and params["tts"] == end
    assert result["already_replicated_range"] == {"from": start.isoformat(), "to": start.isoformat()}
    assert result["local_retained_range"] == {"from": None, "to": None}
    assert result["estimated_missing_records"] is None and result["policy_exclusions"] is None
    for denied in [None, ReadGrant(uuid4(), "model", frozenset({"$.power"})),
                   ReadGrant(origin, "model", frozenset({"$.other"}))]:
        grants[mapped] = denied
        assert (await preview(origin))["already_replicated_range"] == {"from": None, "to": None}
    read.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["signal_operational", "signal_recorded", "model_recorded"])
async def test_backfill_worker_scopes_replay(monkeypatch, mode):
    tenant, job_id, origin, resource, source = [uuid4() for _ in range(5)]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    field = mode == "model_recorded"
    selector = {"model_fields": [{"model_id": str(source), "field_path": "$.power"}]} if field else {"resource_ids": [str(resource)]}
    job = {"id": job_id, "origin_installation_id": origin, "status": "QUEUED", "history_mode": mode,
           "selector_json": selector, "from_ts": start, "to_ts": start + timedelta(hours=1)}
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[job, None, job]))
    read = AsyncMock(return_value=[] if mode == "signal_operational" else [{
        "source_id": source, "resource_id": resource, "physical_db": "managed_db", "physical_subtable": "records",
        "target_column": "power", "field_path": "$.power" if field else None,
    }])
    monkeypatch.setattr(delivery, "fetch_all", read)
    monkeypatch.setattr(delivery, "execute", AsyncMock())
    capture = AsyncMock(return_value={"captured": 1})
    monkeypatch.setattr(delivery, "capture_records", capture)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(delivery, "load_resource_ancestors", AsyncMock(return_value={}))
    client = SimpleNamespace(query_rows=AsyncMock(return_value=[{"ts": start, "power": 0, "unselected": 42}]))
    monkeypatch.setattr(history, "get_history_provider", lambda: None if mode == "signal_operational" else SimpleNamespace(client=client))
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: None)
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=1))

    await delivery.run_backfill_job_on_edge(object(), tenant_id=tenant, job_id=job_id)
    _, sql, params = read.call_args.args
    records = capture.call_args.kwargs["records"]
    if mode == "signal_operational":
        assert "FROM observations" in sql and "s.resource_id = ANY(:resource_ids)" in sql
        assert params["resource_ids"] == [resource]
        assert not records
    elif field:
        assert params["kind"] == "model_field"
        assert "f.model_id = b.model_id AND f.field_path = b.model_field_path" in sql
        assert records[0]["field_path"] == "$.power" and records[0]["value"] == {"power": 0}
    else:
        assert params["kind"] == "signal" and params["resource_ids"] == [resource]
        assert "s.resource_id = ANY(:resource_ids)" in sql
        assert records[0]["resource_id"] == resource and records[0]["value"] == {"power": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [False, True])
async def test_edge_preview_scopes_acked_history_to_local_epoch_and_window(monkeypatch, selected):
    tenant, origin, signal = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(history, "get_history_provider", lambda: None)
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=4))
    read = AsyncMock(return_value={})
    monkeypatch.setattr(delivery, "fetch_one", read)

    async def preview(origin_id):
        return await delivery.preview_backfill_coverage(
            SimpleNamespace(execute=object()), tenant_id=tenant, origin_installation_id=origin_id,
            history_mode="signal_operational", from_ts=start, to_ts=end,
            selector={"signal_ids": [str(signal)]} if selected else {},
        )

    with pytest.raises(AppError) as exc:
        await preview(uuid4())
    assert exc.value.code == "INVALID_BACKFILL_ORIGIN"
    read.assert_not_awaited()

    await preview(origin)
    _, sql, params = read.await_args_list[0].args
    assert "e.source_epoch = :ep" in sql and "e.state = 'ACKED'" in sql
    assert ">= :fts" in sql and "< :tts" in sql
    assert params["ep"] == 4 and params["fts"] == start and params["tts"] == end
    if selected:
        assert params["signal_ids"] == [signal]
    else:
        _, sql, params = read.await_args_list[1].args
        assert "source_epoch = :ep" in sql and "origin_installation_id = :oid" in sql
        assert params["ep"] == 4 and params["oid"] == origin
