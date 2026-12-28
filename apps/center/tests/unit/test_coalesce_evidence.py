"""Trace the evaluator's actual coalesce branch without retaining additional raw values."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from factorix.application import data_sources
from factorix.application.model_evidence import display_expression, latest_input_metadata, latest_outcomes
from factorix.domain import body as B
from factorix.domain import rules as R
from factorix.modules import common, models_engine as E
from factorix.platform.permissions import METADATA_READ

NOW = datetime(2026, 12, 27, 18, tzinfo=timezone.utc)
NODE, ORIGIN, ASSET, A, B_ID, POINT = [uuid4() for _ in range(6)]
SID = str(A)
CATALOG = R.Catalog(
    [{"id": ASSET, "type_key": "machine", "name": "Equipment", "code": "K1", "parent_id": None}],
    [
        {"id": A, "resource_id": ASSET, "key": "power", "unit": "kW", "origin_installation_id": ORIGIN},
        {"id": B_ID, "resource_id": ASSET, "key": "reserve", "unit": "kW"},
    ],
)
REF = "{{sig:" + SID + "}}"
ALTERNATE = "{{sig:" + str(B_ID) + "}}"
EXPR = f"coalesce({REF}, 0)"


def spec(expression=EXPR, count=1):
    return {"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "mode": "calculated", "expr": expression, "key": f"power_{i}"} for i in range(count)
    ]}}


def calculate(samples, quality, expr=EXPR, count=1):
    ctx = B.BodyContext(catalog=CATALOG, qualities=quality, capture_coalesce=True)
    res = B.evaluate_detailed(spec(expr, count), samples, ctx, NOW)
    assert not res.errors
    metadata = latest_input_metadata(res.coalesce_traces, samples, quality, CATALOG)
    return res, metadata


@pytest.mark.parametrize(("sample", "quality", "expected", "availability", "fallbacks"), [
    (R.Sample(0, source_time=NOW), "GOOD", 0, "PRESENT", 0),
    (None, "NO_DATA", 0, "MISSING", 1),
    (R.Sample(None, source_time=NOW), "GOOD", 0, "NULL", 1),
    (R.Sample(44.3, source_time=NOW - timedelta(minutes=5)), "STALE", 44.3, "PRESENT", 0),
    (R.Sample(42.7, received_time=NOW), "BAD", 42.7, "PRESENT", 0),
])
def test_coalesce_uses_actual_branch_not_output_equality(sample, quality, expected, availability, fallbacks):
    result, proof = calculate({SID: sample}, {SID: quality})
    assert result.body == {"power_0": expected}
    assert result.text == B.evaluate_detailed(spec(), {SID: sample}, now=NOW).text
    record = proof["power_0"]
    assert (record["calls"], record["fallbacks"], record["unresolved"]) == (1, fallbacks, 0)
    [item] = record["inputs"]
    assert item["quality"] == quality and item["availability"] == availability
    assert "value" not in item
    assert item["sample_at"] == (sample.ts.isoformat() if sample else None)
    assert item["received_time_used"] == bool(sample and sample.received_time)
    assert item["origin"] == str(ORIGIN) and item["unit"] == "kW"


def test_no_second_evaluation_no_inactive_branches_and_bounded_metadata():
    samples = {SID: R.Sample(17.5328), str(B_ID): R.Sample(4.1614)}
    result, proof = calculate(samples, {}, f"coalesce({REF}, {ALTERNATE}, 0)")
    assert result.body == {"power_0": 17.5328}
    assert [item["id"] for item in proof["power_0"]["inputs"]] == [SID]
    assert "17.5328" not in json.dumps(proof)
    _, proof = calculate({}, {}, f"coalesce({REF}, {ALTERNATE})")
    assert proof["power_0"]["unresolved"] == 1
    assert len(proof["power_0"]["inputs"]) == 2
    _, proof = calculate(samples, {}, count=64)
    assert 0 < len(proof) <= 16 and len(json.dumps(proof)) <= 8192
    assert not B.evaluate_detailed(spec(), samples, now=NOW).coalesce_traces
    assert not B.evaluate_detailed(spec(), samples, B.BodyContext(capture_coalesce=True), NOW, commit=False).coalesce_traces


async def test_receipts_keep_original_fields_while_latest_gets_only_metadata(monkeypatch):
    saved = {}

    async def write(_, sql, params):
        if "INSERT INTO model_state" in sql:
            saved["current"] = json.loads(params["outcomes"][0])
        if "INSERT INTO integration_model_receipts" in sql:
            saved["receipt"] = json.loads(params["outcomes"][0])

    monkeypatch.setattr(E, "execute", write)
    result = await E.evaluate_once(object(), uuid4(), B.compile_spec(spec()), CATALOG, NOW, R.FilterState(), {}, {})
    metadata = latest_input_metadata(result.coalesce_traces, {}, {}, CATALOG)
    original = {"power_0": {"quality": "NO_DATA"}}
    row = {"group_id": uuid4(), "tenant_id": uuid4(), "body": result.text, "sampled_at": NOW, "errors_json": "[]",
           "error_count": 0, "model_revision": 2, "evaluation_epoch": 4, "evaluation_id": uuid4(),
           "field_outcomes": original, "input_metadata": metadata}
    await E.write_samples(object(), [row])
    assert saved["current"]["power_0"]["coalesce"]["fallbacks"] == 1
    assert saved["receipt"] == original == {"power_0": {"quality": "NO_DATA"}}

async def test_inspector_checks_permission_scope_epoch_revision_origin_and_unit_before_disclosure(monkeypatch):
    source = {"kind": "model_field", "model_id": uuid4(), "replica": False, "revision": 2, "field_path": "power_0"}
    visible = {"kind": "signal", "replica": True, "point_id": A, "label": "Power", "key": "power",
               "origin_label": "Plant A", "origin_id": ORIGIN, "unit": "kW", "resource_id": ASSET, "asset_path": ["Equipment"]}
    result, metadata = calculate({SID: R.Sample(0, source_time=NOW)}, {SID: "GOOD"})
    field_outcomes = latest_outcomes({"field_outcomes": {"power_0": {"quality": "GOOD"}}, "input_metadata": metadata})
    model = dict(spec_json=spec(), evaluation_id=uuid4(), body_text=result.text, field_outcomes=field_outcomes, epoch=3,
                 evaluation_epoch=3, schema_revision=2, state="RUNNING", sampled_at=NOW, sample_ms=1000)
    sources = [visible]

    async def page(*args, **kwargs):
        return {"items": [source] if kwargs["ids"] == [POINT] else sources}

    async def describe(_s, _t, items):
        return items

    async def fetch(_session, sql, args):
        if "SELECT MIN(s.timezone)" in sql:
            assert args["assets"] == [ASSET]
            return {"timezone": "Asia/Ho_Chi_Minh"}
        return model

    monkeypatch.setattr(data_sources, "source_page", page)
    monkeypatch.setattr(data_sources, "describe", describe)
    monkeypatch.setattr(common, "fetch_one", fetch)

    async def read(permissions=(METADATA_READ,)):
        response = await data_sources.inspect_source(object(), uuid4(), NODE, POINT, node_label="Center", permissions=permissions)
        return response["calculation"]

    trace = await read()
    assert trace["display_expression"] == "coalesce([Plant A · Equipment · Power], 0)"
    assert trace["evidence"] == "COALESCE_METADATA"
    assert trace["decisions"] == {"calls": 1, "fallbacks": 0, "unresolved": 0}
    assert trace["observations"][0]["availability"] == "PRESENT"
    assert "value" not in trace["observations"][0]
    assert "observations" not in await read(())
    for key in ("epoch", "schema_revision"):
        model[key] += 1
        assert "observations" not in await read()
        model[key] -= 1
    for key, changed in (("origin_id", uuid4()), ("unit", "kWh"), ("resource_id", uuid4()), ("replica", False)):
        old = visible[key]
        visible[key] = changed
        assert (await read())["evidence"] == "OUTPUT_ONLY"
        visible[key] = old
    assert "site_timezone" not in trace
    visible.update(replica=False, origin_id=NODE)
    field_outcomes["power_0"]["coalesce"]["inputs"][0]["origin"] = None
    local = await read()
    assert local["site_timezone"] == "Asia/Ho_Chi_Minh"
    assert local["evidence"] == "COALESCE_METADATA"
    visible.update(replica=True, origin_id=ORIGIN)
    field_outcomes["power_0"]["coalesce"]["inputs"][0]["origin"] = str(ORIGIN)
    sources.clear()
    revoked = await read()
    assert "observations" not in revoked and "decisions" not in revoked and "display_expression" not in revoked
    assert revoked["expression"] is None and revoked["evidence"] == "OUTPUT_ONLY"


def test_formula_label_does_not_replace_token_shaped_literal():
    assert display_expression(f'"{REF}"', {}) == f'"{REF}"'


def test_receipt_budget_local_missing_and_delayed_and_unknown_remote_epoch():
    from factorix.application.model_evidence import receipt_outcomes

    catalog = R.Catalog([], [{"id": A, "resource_id": ASSET, "key": "input", "revision": 2}])
    for sample, quality in ((None, "NO_DATA"), (R.Sample(0, source_time=NOW - timedelta(minutes=5)), "STALE")):
        samples = {SID: sample}
        result, _ = calculate(samples, {SID: quality}, count=16)
        metadata = latest_input_metadata(result.coalesce_traces, samples, {SID: quality}, catalog)
        original = {path: {"quality": "GOOD"} for path in metadata}
        row = dict(field_outcomes=original, input_metadata=metadata)
        saved = receipt_outcomes(row, result.body, catalog, samples)
        assert 0 < len(json.dumps(saved)) - len(json.dumps(original)) <= 2048
        proof = saved["power_0"]["inspector_v1"]
        assert proof["zero"] is True
        assert proof["fallbacks"] == (1 if sample is None else 0)
        assert proof["inputs"][0]["quality"] == quality
        assert "value" not in proof["inputs"][0]
        assert "inspector_v1" not in json.dumps(latest_outcomes(row))
        withheld = {**row, "field_outcomes": {"power_0": {"quality": "BAD"}}}
        assert receipt_outcomes(withheld, result.body, catalog, samples)["power_0"]["inspector_v1"]["zero"] is False
        remote = R.Catalog([], [{"id": A, "resource_id": ASSET, "key": "input", "revision": 2,
                                 "origin_installation_id": ORIGIN}])
        row["input_metadata"] = latest_input_metadata(result.coalesce_traces, samples, {SID: quality}, remote)
        assert receipt_outcomes(row, result.body, remote, samples) == original
