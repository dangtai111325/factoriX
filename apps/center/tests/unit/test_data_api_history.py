"""Service and TDengine adapter boundary checks. All providers are in memory."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from factorix.application.data_api import history as h
from factorix.application.data_api import signal_reader as sr
from factorix.application.integration_access import Application, Principal, Scope
from factorix.modules.history_repository import TDengineHistoryRepository
from factorix.modules.providers import HistoricalPage, HistoricalPoint
from factorix.platform.errors import AppError
from factorix.platform.tdengine import TDEngineError

START = datetime(2026, 12, 24, tzinfo=timezone.utc)
END = START + timedelta(minutes=1)
TENANT, INSTALLATION, SID, MIRROR, EDGE, EDGE_TENANT = (uuid4() for _ in range(6))
PRINCIPAL = Principal(uuid4(), uuid4(), TENANT, INSTALLATION, 1)


def request(*ids, mode="operational", limit=2, cursor=None):
    return h.HistoryRequest.model_validate({
        "from": START, "to": END, "limit": limit,
        "series": [{"point_id": str(sid), "mode": mode, "cursor": cursor} for sid in ids],
    })


def row(sid, replica=False):
    return dict(
        id=sid, original_id=uuid4() if replica else sid, origin_id=EDGE if replica else INSTALLATION,
        otid=EDGE_TENANT if replica else TENANT, replica=replica, epoch=3, version=1, data_type="float64",
        unit="C", expected_interval_ms=1000, history_modes=["signal_operational"] if replica else [],
    )


def point(seconds, quality="GOOD", value=1.5):
    timestamp = START + timedelta(seconds=seconds)
    return HistoricalPoint(
        id=str(uuid4()), event_uid=str(uuid4()), signal_id=SID, event_time=timestamp, received_time=timestamp,
        source_time=None, value_type="float64", value=value, unit="C", quality=quality, reason_code=None,
        origin="LIVE", config_revision=1, data_epoch=3,
    )


@pytest.fixture
def history(monkeypatch):
    local, replica = row(SID), row(MIRROR, True)
    scope = Scope(frozenset({"history.read"}), frozenset([sr._grant(local), sr._grant(replica)]))
    app = Application(PRINCIPAL.application_id, TENANT, INSTALLATION, "MES", "", True, 1, scope)
    access = SimpleNamespace(revalidate=AsyncMock(return_value=app))
    service = h.HistoryReader(object(), access, snapshot="catalog-1")
    provider = AsyncMock()
    monkeypatch.setattr(h, "get_history_provider", lambda: provider)
    monkeypatch.setattr(sr, "history_state", lambda: {"history": True, "pg_fallback": True})
    monkeypatch.setattr(sr, "fetch_all", AsyncMock(return_value=[]))
    rows = {SID: local, MIRROR: replica}

    async def lookup(app, permission, *, ids, count):
        assert permission == "history.read"
        return [rows[sid] for sid in ids if sid in rows]

    service.reader._rows = AsyncMock(side_effect=lookup)
    return SimpleNamespace(service=service, provider=provider, rows=rows, access=access)


def test_contract_accepts_utc_windows_and_rejects_ambiguous_or_unbounded():
    body = request(SID).model_dump(by_alias=True)
    body["from"] = "2026-12-24T07:00:00+07:00"
    assert h.HistoryRequest.model_validate(body).start == START
    for change in (
        {"from": START.replace(tzinfo=None)}, {"from": START.timestamp()}, {"to": START},
        {"to": START + timedelta(days=32)}, {"limit": 1001}, {"limit": True},
        {"series": body["series"] * 2}, {"series": []},
        {"series": [{"point_id": str(SID), "mode": "reconstructed"}]},
        {"series": [{"point_id": str(uuid4()), "mode": "operational"} for _ in range(6)], "limit": 1000},
    ):
        with pytest.raises(ValidationError):
            h.HistoryRequest.model_validate(body | change)


@pytest.mark.asyncio
async def test_int64_and_text_history_change_type_only_when_serialized(history):
    boundaries = [2**53 - 1, 2**53, 2**53 + 1, 2**63 - 1]
    values = [*boundaries, *(-n for n in boundaries), -(2**63)]
    history.rows[SID]["data_type"] = "int64"
    history.provider.query_raw.return_value = HistoricalPage(
        [replace(point(i, value=value), value_type="int64") for i, value in enumerate(values)], None,
    )
    series = (await history.service.query(PRINCIPAL, request(SID, limit=len(values)))).series[0]
    assert [p.value for p in series.points] == values and all(type(p.value) is int for p in series.points)
    assert [p["value"] for p in series.model_dump(mode="json")["points"]] == [
        str(v) if abs(v) >= 2**53 else v for v in values
    ]
    for value in ("0012", "9007199254740993", False, None):
        sample = h.HistoryPoint(id="sample", timestamp=START, source_time=None, value=value, quality="GOOD", unit=None)
        assert sample.value == value and sample.model_dump(mode="json")["value"] == value
    with pytest.raises(ValidationError):
        h.HistoryPoint(id="sample", timestamp=START, source_time=None, value=float("inf"), quality="GOOD", unit=None)


@pytest.mark.asyncio
async def test_local_quality_gap_and_pagination(history):
    history.provider.query_raw.side_effect = [
        HistoricalPage([point(1, value=0.0), point(13, quality="BAD"), point(35)], None),
        HistoricalPage([point(35, quality="INVALID")], None),
    ]
    first = (await history.service.query(PRINCIPAL, request(SID))).series[0]
    assert first.good_count == 1 and first.points[0].value == 0.0
    assert first.gaps.gap_count == 0 and first.gaps.threshold_ms == 12000
    assert first.page_to == START + timedelta(seconds=13)
    assert first.next_cursor
    options = history.provider.query_raw.await_args.kwargs
    assert options["strict_epoch"] and options["active_epoch"] == 3 and options["limit"] == 3
    second = (await history.service.query(PRINCIPAL, request(SID, cursor=first.next_cursor))).series[0]
    assert second.points[0].quality == "UNCERTAIN" and second.good_count == 0
    assert second.gaps.gap_count == 2 and second.gaps.max_silence_ms == 25000
    assert second.next_cursor is None and second.page_to == END
    assert history.provider.query_raw.await_args.kwargs["start"] == first.page_to + timedelta(microseconds=1)


@pytest.mark.asyncio
async def test_invalid_cursors_fail_before_provider(history):
    history.provider.query_raw.return_value = HistoricalPage([point(1), point(2), point(3)], None)
    cursor = (await history.service.query(PRINCIPAL, request(SID))).series[0].next_cursor
    for changed in (request(SID, cursor=cursor + "x"), request(SID, cursor=cursor, limit=1),
                    request(MIRROR, cursor=cursor)):
        with pytest.raises(AppError) as error:
            await history.service.query(PRINCIPAL, changed)
        assert error.value.code == "INVALID_CURSOR"
    history.service.snapshot = "catalog-2"
    with pytest.raises(AppError):
        await history.service.query(PRINCIPAL, request(SID, cursor=cursor))
    history.provider.query_raw.assert_awaited_once()
    history.provider.query_replica_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_hidden_points_or_disallowed_modes_do_not_return_partials(history):
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, request(SID, uuid4()))
    assert error.value.status == 404
    history.rows[MIRROR]["history_modes"] = []
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, request(SID, MIRROR))
    assert error.value.status == 422
    history.provider.query_raw.assert_not_awaited()
    history.provider.query_replica_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_replica_reads_exact_operational_stream(history):
    history.provider.query_replica_history.return_value = ([dict(
        event_time=START, event_key="event", source_time=None, value=0, source_quality="GOOD",
        stream_kind="signal_operational", is_null=True,
    )], False)
    result = (await history.service.query(PRINCIPAL, request(MIRROR))).series[0]
    assert result.origin_id == str(EDGE) and result.epoch == 3
    assert result.points[0].value is None and result.good_count == 0
    options = history.provider.query_replica_history.await_args.kwargs
    assert options["strict_epoch"] and options["active_epoch"] == 3 and options["mapped_source_id"] == MIRROR
    assert options["stream_kinds"] == ("signal_operational",)
    history.provider.query_raw.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_managed_dataset_only(history, monkeypatch):
    dataset = uuid4()
    bindings = AsyncMock(return_value=[{"signal_id": SID, "dataset_id": dataset}])
    monkeypatch.setattr(sr, "fetch_all", bindings)
    sample = replace(point(1), dataset_id=dataset, record_kind="MANAGED_RECORDED")
    history.provider.query_raw.return_value = HistoricalPage([sample], None, fidelity="managed_recorded")
    result = (await history.service.query(PRINCIPAL, request(SID, mode="recorded"))).series[0]
    assert result.gaps.threshold_ms is None and result.gaps.coverage_pct is None
    assert history.provider.query_raw.await_args.kwargs["dataset_id"] == dataset
    bindings.return_value.append({"signal_id": SID, "dataset_id": uuid4()})
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, request(SID, mode="recorded"))
    assert error.value.code == "HISTORY_MODE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_recheck_source_identity_after_read(history):
    async def read(*args, **kwargs):
        history.rows[SID] = {**history.rows[SID], "epoch": 4}
        return HistoricalPage([point(1)], None)

    history.provider.query_raw.side_effect = read
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, request(SID))
    assert error.value.code == "HISTORY_CHANGED"


@pytest.mark.asyncio
async def test_no_fallback_on_bad_provider_or_oversize(history):
    for page in (HistoricalPage([point(60)], None), HistoricalPage([point(1)], None, downsampled=True),
                 HistoricalPage([point(1, value="x" * (h.MAX_BYTES + 1))], None)):
        history.provider.query_raw.return_value = page
        with pytest.raises(AppError):
            await history.service.query(PRINCIPAL, request(SID))
    history.provider.query_raw.side_effect = TDEngineError("OFFLINE", "failed")
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, request(SID))
    assert error.value.status == 503


@pytest.mark.asyncio
async def test_provider_strict_epoch_is_opt_in():
    client = SimpleNamespace(config=SimpleNamespace(db_prefix="fx_t_"), query_rows=AsyncMock(return_value=[]))
    provider = TDengineHistoryRepository(client)
    provider._signal_meta_map = AsyncMock(return_value={SID: {"data_type": "float64"}})
    for strict, operator in ((False, ">="), (True, "=")):
        await provider.query_raw(TENANT, signal_id=SID, start=START, end=END, limit=2, active_epoch=3, strict_epoch=strict)
        assert f"\x60data_epoch\x60 {operator} 3" in client.query_rows.await_args.args[0]
        await provider.query_replica_history(
            TENANT, mapped_source_id=MIRROR, stream_kinds=("signal_operational",), value_type="float64",
            active_epoch=3, start_dt=START, end_dt=END, max_points=2, strict_epoch=strict,
        )
        assert f"\x60origin_epoch\x60 {operator} 3" in client.query_rows.await_args.args[0]



@pytest.mark.asyncio
async def test_availability_reports_window_edges_not_proven_coverage(history):
    timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
    sample = replace(point(1), event_time=timestamp, received_time=timestamp)
    history.provider.query_raw.return_value = HistoricalPage([sample], None)
    result = await history.service.availability(PRINCIPAL, str(SID))
    assert result.reason is None
    assert result.modes[0].first_sample == result.modes[0].last_sample == timestamp
    assert result.scanned_to - result.scanned_from == timedelta(days=31)
    assert [call.kwargs["order"] for call in history.provider.query_raw.await_args_list] == ["oldest", "newest"]
    history.rows[MIRROR]["history_modes"] = []
    result = await history.service.availability(PRINCIPAL, str(MIRROR))
    assert result.reason == "NOT_REPLICATED" and not result.modes
    history.provider.query_replica_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_aggregate_quality_and_half_open_buckets(history):
    query = h.AggregateRequest.model_validate({
        "series": [{"point_id": str(SID), "mode": "operational"}], "from": START, "to": END,
        "bucket_ms": 10000, "method": "sum",
    })
    history.provider.query_raw.return_value = HistoricalPage([
        point(0, value=0), point(8, value=1.25), point(10, value=8.0), point(15, quality="BAD"),
    ], None)
    result = await history.service.aggregate(PRINCIPAL, query)
    buckets = result.series[0].buckets
    assert len(buckets) == 6
    assert buckets[0].status == "VALID" and buckets[0].value == 1.25
    assert buckets[1].status == "INCOMPLETE" and buckets[1].value is None
    assert buckets[1].sample_count == 2 and buckets[1].good_count == 1
    assert buckets[2].status == "EMPTY" and buckets[2].value is None
    assert buckets[0].end == buckets[1].start
    assert buckets[-1].end == END
    from factorix.application.data_api.history_contracts import DetailedAggregateResponse

    detail = DetailedAggregateResponse.model_validate(result, from_attributes=True)
    assert [(b.used_count, b.excluded_count, b.ineligible_count) for b in detail.series[0].buckets[:3]] == [
        (2, 0, 0), (0, 2, 1), (0, 0, 0),
    ]
    assert "used_count" not in result.model_dump_json()
    history.provider.query_raw.return_value = HistoricalPage([point(1), point(2), point(3)], None)
    with pytest.raises(AppError) as error:
        await history.service.aggregate(PRINCIPAL, query.model_copy(update={"limit": 2}))
    assert error.value.code == "HISTORY_TOO_LARGE"


@pytest.mark.asyncio
async def test_aggregate_does_not_treat_long_gap_as_valid_total(history):
    query = h.AggregateRequest.model_validate({
        "series": [{"point_id": str(SID), "mode": "operational"}], "from": START, "to": END,
        "bucket_ms": 60000, "method": "avg",
    })
    history.provider.query_raw.return_value = HistoricalPage([point(2), point(50)], None)
    result = await history.service.aggregate(PRINCIPAL, query)
    bucket = result.series[0].buckets[0]
    assert bucket.status == "INCOMPLETE" and bucket.value is None
    assert bucket.gaps.gap_count == 1 and bucket.gaps.max_silence_ms == 48000


def test_aggregate_rejects_cursor_and_excessive_bucket_count():
    query = {"series": [{"point_id": str(SID), "mode": "operational"}], "from": START, "to": END,
             "bucket_ms": 1000, "method": "avg"}
    with pytest.raises(ValidationError):
        h.AggregateRequest.model_validate({**query, "to": START + timedelta(days=1)})
    with pytest.raises(ValidationError):
        h.AggregateRequest.model_validate({**query, "series": [{**query["series"][0], "cursor": "opaque"}]})
    single = h.HistoryQuery.model_validate({"from": START, "to": END, "mode": "operational"})
    assert single.request(str(SID)).series[0].point_id == str(SID)



@pytest.mark.asyncio
async def test_mixed_model_history_requires_current_identity_and_authorized_provider(history, monkeypatch):
    from factorix.application.data_api import model_reader
    from factorix.application.integration_access import Grant

    field = uuid4()
    model = uuid4()
    info = {
        **row(field), "id": field, "original_id": model, "model_id": model, "valid_from": START,
        "field_id": field, "field_path": "kpi/power", "schema_revision": 1,
    }
    current = history.access.revalidate.return_value
    scope = replace(current.scope, grants=current.scope.grants | {
        Grant(INSTALLATION, "model_field", model, field_path="kpi/power", field_id=str(field))
    })
    history.access.revalidate.return_value = replace(current, scope=scope)
    monkeypatch.setattr(model_reader.ModelReader, "history_targets", AsyncMock(return_value={field: info}))
    from hashlib import sha256
    from factorix.application.data_api import model_history

    at = START + timedelta(seconds=1)
    body = '{"kpi":{"power":42.0}}'
    receipt = {
        "sampled_at": at, "evaluation_id": uuid4(), "body_digest": sha256(body.encode()).digest(),
        "outcome": {"quality": "GOOD"},
    }
    records = AsyncMock(return_value=[receipt])
    monkeypatch.setattr(model_history, "fetch_all", records)
    sample = SimpleNamespace(sampled_at=at, group_id=model, data_epoch=info["epoch"], body=body)
    snapshots = SimpleNamespace(snapshots_at=AsyncMock(return_value=[sample]))
    monkeypatch.setattr(h, "get_model_snapshot_provider", lambda: snapshots)
    history.provider.query_raw.return_value = HistoricalPage([point(1)], None)
    query = h.HistoryRequest.model_validate({
        "from": START, "to": END, "series": [
            {"point_id": str(SID), "mode": "operational"}, {"point_id": str(field), "mode": "snapshot"},
        ],
    })
    result = await history.service.query(PRINCIPAL, query)
    assert [item.fidelity for item in result.series] == ["operational_full", "model_snapshots"]
    assert result.series[1].points[0].value == 42.0
    assert result.series[1].points[0].id == str(receipt["evaluation_id"])
    assert records.await_args.args[0] is history.service.session
    snapshots.snapshots_at.assert_awaited_once_with(TENANT, model, [at], epoch=info["epoch"])
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, query.model_copy(update={"start": START - timedelta(seconds=1)}))
    assert error.value.code == "HISTORY_BEFORE_REVISION"
    info["replica"] = True
    with pytest.raises(AppError) as error:
        await history.service.query(PRINCIPAL, query)
    assert error.value.code == "HISTORY_MODE_UNAVAILABLE"
    records.assert_awaited_once()



@pytest.mark.asyncio
async def test_known_type_uses_single_provider_read_with_no_metadata_fallback():
    client = SimpleNamespace(config=SimpleNamespace(db_prefix="fx_t_"), query_rows=AsyncMock(return_value=[]))
    provider = TDengineHistoryRepository(client)
    provider._signal_meta_map = AsyncMock(return_value={SID: {"data_type": "float64"}})
    await provider.query_raw(TENANT, signal_id=SID, start=START, end=END, limit=2, active_epoch=3,
                             strict_epoch=True, value_type="float64")
    provider._signal_meta_map.assert_not_awaited()
    client.query_rows.assert_awaited_once()
    await provider.query_raw(TENANT, signal_id=SID, start=START, end=END, limit=2, active_epoch=3,
                             strict_epoch=False, value_type="float64")
    provider._signal_meta_map.assert_awaited_once()
