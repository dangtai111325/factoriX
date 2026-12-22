"""W11 Raw inherit API contract: versioned audit + config notify, default true, mirror deny."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from factorix.application.collector import signal_bulk as SB
from factorix.application.collector import signals as SIG
from factorix.application.collector.schemas import (
    SignalBulkIn,
    SignalBulkItem,
    SignalBulkPropertiesIn,
    SignalPatch,
)
from factorix.application.replication import adapters as ADAPT
from factorix.application.replication import catalog_export
from factorix.platform.errors import AppError


def _mirror_denied():
    async def _deny(_session: Any, _tenant: UUID, _entity: UUID) -> None:
        raise AppError(403, "MIRROR_READ_ONLY", "Mirrored resource belongs to an Edge node and is read-only on Center.")

    return _deny


# ---------------------------------------------------------------------------
# Patch signal
# ---------------------------------------------------------------------------


class _PatchEnv:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tenant, self.actor, self.signal = uuid4(), uuid4(), uuid4()
        self.current: dict[str, Any] = {
            "id": self.signal,
            "version": 4,
            "status": "ACTIVE",
            "display_name": "Temp",
            "description": "",
            "unit": "C",
            "expected_interval_ms": 1000,
            "raw_inherit": True,
            "raw_policy_changed_at": None,
        }
        self.audits: list[dict[str, Any]] = []
        self.notifies: list[UUID] = []
        self.updates: list[dict[str, Any]] = []

        async def _signal(_s: Any, _t: UUID, _sid: UUID) -> dict[str, Any]:
            return dict(self.current)

        async def _current_sources(_s: Any, _t: UUID, _ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
            return {}

        async def _execute_rowcount(_s: Any, sql: str, params: dict[str, Any]) -> int:
            self.updates.append({"sql": sql, "params": params})
            if int(params["version"]) != int(self.current["version"]):
                return 0
            self.current["version"] = int(params["version"]) + 1
            self.current["raw_inherit"] = bool(params["raw_inherit"])
            if params["raw_changed"]:
                self.current["raw_policy_changed_at"] = params["now"]
            return 1

        async def _audit(_s: Any, **kw: Any) -> None:
            self.audits.append(kw)

        async def _notify(_s: Any, tid: UUID) -> None:
            self.notifies.append(tid)

        async def _noop(*_a: Any, **_k: Any) -> None:
            return None

        monkeypatch.setattr(SIG, "_signal", _signal)
        monkeypatch.setattr(SIG, "_current_sources", _current_sources)
        monkeypatch.setattr(SIG, "execute_rowcount", _execute_rowcount)
        monkeypatch.setattr(SIG, "audit", _audit)
        monkeypatch.setattr(SIG, "_notify_config_changed", _notify)
        monkeypatch.setattr(SIG, "assert_not_mirrored_id", _noop)
        monkeypatch.setattr(catalog_export, "emit_catalog_change_safely", _noop)

    async def patch(self, **fields: Any) -> dict[str, Any]:
        return await SIG.patch_signal(
            object(), self.tenant, self.actor, self.signal, SignalPatch(version=self.current["version"], **fields), "corr"
        )


@pytest.mark.asyncio
async def test_patch_raw_off_then_on_audits_exact_values_and_notifies(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _PatchEnv(monkeypatch)

    await env.patch(raw_inherit=False)
    (off_update,) = env.updates
    assert off_update["params"]["raw_inherit"] is False
    assert off_update["params"]["raw_changed"] is True
    assert "raw_policy_changed_at = CASE WHEN :raw_changed THEN :now" in off_update["sql"]
    assert env.notifies == [env.tenant]
    off_audit = env.audits[-1]
    assert off_audit["event_type"] == "SIGNAL_UPDATE"
    assert off_audit["before"]["raw_inherit"] is True
    assert off_audit["after"]["raw_inherit"] is False

    await env.patch(raw_inherit=True)
    on_update = env.updates[-1]
    assert on_update["params"]["raw_inherit"] is True
    assert on_update["params"]["raw_changed"] is True
    assert env.notifies == [env.tenant, env.tenant]
    on_audit = env.audits[-1]
    assert on_audit["before"]["raw_inherit"] is False
    assert on_audit["after"]["raw_inherit"] is True


@pytest.mark.asyncio
async def test_patch_metadata_does_not_change_raw_policy_or_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _PatchEnv(monkeypatch)
    await env.patch(display_name="Temperature")
    update = env.updates[-1]
    assert update["params"]["raw_inherit"] is True
    assert update["params"]["raw_changed"] is False
    assert env.notifies == []
    audit = env.audits[-1]
    assert "raw_inherit" not in audit["before"] and "raw_inherit" not in audit["after"]


@pytest.mark.asyncio
async def test_patch_raw_explicit_null_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _PatchEnv(monkeypatch)
    with pytest.raises(AppError) as exc:
        await env.patch(raw_inherit=None)
    assert exc.value.status == 422 and exc.value.code == "RAW_INHERIT"
    assert env.updates == [] and env.audits == [] and env.notifies == []


@pytest.mark.asyncio
async def test_patch_signal_mirror_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SIG, "assert_not_mirrored_id", _mirror_denied())
    monkeypatch.setattr(SIG, "_signal", AsyncMock(side_effect=AssertionError("must not load mirrored signal")))
    with pytest.raises(AppError) as exc:
        await SIG.patch_signal(object(), uuid4(), uuid4(), uuid4(), SignalPatch(version=1, raw_inherit=False), "corr")
    assert exc.value.status == 403 and exc.value.code == "MIRROR_READ_ONLY"


# ---------------------------------------------------------------------------
# Bulk create
# ---------------------------------------------------------------------------


class _BulkCreateEnv:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tenant, self.actor, self.resource = uuid4(), uuid4(), uuid4()
        self.inserts: list[dict[str, Any]] = []
        self.payloads: list[dict[str, Any]] = []
        self.notify = AsyncMock()

        async def _fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
            if "FROM resources" in sql:
                return {"id": self.resource, "archived_at": None, "site_id": None}
            if "SELECT id FROM signal_definitions" in sql:
                return None
            raise AssertionError(sql[:80])

        async def _execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
            if "INSERT INTO signal_definitions" in sql:
                self.inserts.append({"sql": sql, "params": params})
                return
            raise AssertionError(sql[:80])

        async def _noop(*_a: Any, **_k: Any) -> None:
            return None

        async def _emit(_s: Any, **kw: Any) -> None:
            self.payloads.append(kw["payload"])

        monkeypatch.setattr(SB, "fetch_one", _fetch_one)
        monkeypatch.setattr(SB, "execute", _execute)
        monkeypatch.setattr(SB, "audit", _noop)
        monkeypatch.setattr(SB, "_notify_config_changed", self.notify)
        monkeypatch.setattr(SB, "assert_not_mirrored_id", _noop)
        monkeypatch.setattr(catalog_export, "emit_catalog_change_safely", _emit)


@pytest.mark.asyncio
async def test_bulk_create_raw_inherit_defaults_true_and_persists_false(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _BulkCreateEnv(monkeypatch)
    body = SignalBulkIn(
        resource_id=str(env.resource),
        items=[
            {"key": "temp", "name": "Temp", "data_type": "float64", "expected_interval_ms": 1000, "raw_inherit": False},
            {"key": "press", "name": "Press", "data_type": "float64", "expected_interval_ms": 1000},
        ],
    )
    result = await SB.bulk_signals(object(), env.tenant, env.actor, body, "corr")
    assert result["count"] == 2
    assert "raw_inherit, raw_policy_changed_at" in env.inserts[0]["sql"]
    assert env.inserts[0]["params"]["raw_inherit"] is False
    assert env.inserts[0]["params"]["raw_policy_changed_at"] is not None
    assert env.inserts[1]["params"]["raw_inherit"] is True
    assert env.inserts[1]["params"]["raw_policy_changed_at"] is None
    assert [p["raw_inherit"] for p in env.payloads] == [False, True]
    assert env.notify.await_count == 1


@pytest.mark.asyncio
async def test_bulk_create_on_mirrored_resource_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SB, "assert_not_mirrored_id", _mirror_denied())
    monkeypatch.setattr(SB, "fetch_one", AsyncMock(side_effect=AssertionError("must not load resource")))
    body = SignalBulkIn(resource_id=str(uuid4()), items=[SignalBulkItem(key="temp", name="Temp", data_type="float64")])
    with pytest.raises(AppError) as exc:
        await SB.bulk_signals(object(), uuid4(), uuid4(), body, "corr")
    assert exc.value.status == 403 and exc.value.code == "MIRROR_READ_ONLY"


# ---------------------------------------------------------------------------
# Bulk properties
# ---------------------------------------------------------------------------


class _BulkPropsDB:
    def __init__(self, signals: dict[UUID, dict[str, Any]]) -> None:
        self.signals = signals
        self.updates: list[dict[str, Any]] = []

    async def fetch_all(self, _session: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM signal_definitions WHERE tenant_id" in sql:
            return [dict(row, id=sid) for sid, row in self.signals.items() if sid in params["ids"]]
        raise AssertionError(sql[:80])

    async def fetch_one(self, _session: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if " ".join(sql.split()).startswith("UPDATE signal_definitions SET unit"):
            row = self.signals[params["id"]]
            if int(row["version"]) != params["version"]:
                return None
            row["version"] = int(row["version"]) + 1
            row["unit"], row["expected_interval_ms"] = params["unit"], params["interval"]
            row["raw_inherit"] = params["raw_inherit"]
            if params["raw_changed"]:
                row["raw_policy_changed_at"] = params["now"]
            self.updates.append(params)
            return {"version": row["version"]}
        raise AssertionError(sql[:80])

    async def execute(self, _session: Any, _sql: str, _params: dict[str, Any]) -> None:
        raise AssertionError("unexpected execute")


def _prop_signal(version: int = 1, raw_inherit: bool = True) -> dict[str, Any]:
    return {
        "version": version,
        "status": "ACTIVE",
        "key": "temp",
        "resource_id": uuid4(),
        "data_type": "float64",
        "display_name": "Temp",
        "unit": "C",
        "expected_interval_ms": 1000,
        "raw_inherit": raw_inherit,
        "raw_policy_changed_at": None,
    }


def _bulk_props_env(monkeypatch: pytest.MonkeyPatch, db: _BulkPropsDB):
    audit = AsyncMock()
    notify = AsyncMock()
    emitted: list[dict[str, Any]] = []

    async def _emit(_s: Any, **kw: Any) -> None:
        emitted.append(kw["payload"])

    async def _noop(*_a: Any, **_k: Any) -> None:
        return None

    for name, value in (
        ("fetch_all", db.fetch_all),
        ("fetch_one", db.fetch_one),
        ("execute", db.execute),
        ("audit", audit),
        ("_notify_config_changed", notify),
        ("assert_not_mirrored_id", _noop),
    ):
        monkeypatch.setattr(SB, name, value)
    monkeypatch.setattr(catalog_export, "emit_catalog_change_safely", _emit)
    return audit, notify, emitted


@pytest.mark.asyncio
async def test_bulk_properties_raw_off_on_audit_notify_and_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = uuid4(), uuid4()
    db = _BulkPropsDB({a: _prop_signal(1, raw_inherit=True), b: _prop_signal(1, raw_inherit=False)})
    audit, notify, emitted = _bulk_props_env(monkeypatch, db)
    body = SignalBulkPropertiesIn(
        items=[{"signal_id": str(a), "version": 1}, {"signal_id": str(b), "version": 1}], raw_inherit=False
    )
    result = await SB.bulk_properties_signals(object(), uuid4(), uuid4(), body, "corr")
    assert result["unchanged"] == [str(b)]
    assert result["updated"] == [{"signal_id": str(a), "version": 2, "changed": ["raw_inherit"]}]
    assert db.updates[0]["raw_inherit"] is False and db.updates[0]["raw_changed"] is True
    assert audit.await_count == 1
    call = audit.await_args.kwargs
    assert call["before"]["raw_inherit"] is True and call["after"]["raw_inherit"] is False
    assert call["after"]["bulk"] is True
    assert notify.await_count == 1
    assert emitted[0]["raw_inherit"] is False

    # Turning inherit back on updates raw_policy_changed_at and audits false -> true.
    db.signals[b]["raw_inherit"] = False
    db.signals[a]["version"] = 2
    db.updates.clear()
    audit.reset_mock()
    notify.reset_mock()
    emitted.clear()
    body_on = SignalBulkPropertiesIn(
        items=[{"signal_id": str(a), "version": 2}, {"signal_id": str(b), "version": 1}], raw_inherit=True
    )
    result_on = await SB.bulk_properties_signals(object(), uuid4(), uuid4(), body_on, "corr")
    assert result_on["count"] == 2 and result_on["unchanged"] == []
    assert all(u["raw_inherit"] is True and u["raw_changed"] is True for u in db.updates)
    assert audit.await_count == 2
    assert audit.await_args.kwargs["before"]["raw_inherit"] is False
    assert audit.await_args.kwargs["after"]["raw_inherit"] is True
    assert notify.await_count == 1
    assert [p["raw_inherit"] for p in emitted] == [True, True]


@pytest.mark.asyncio
async def test_bulk_properties_raw_explicit_null_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    a = uuid4()
    db = _BulkPropsDB({a: _prop_signal(1)})
    audit, notify, emitted = _bulk_props_env(monkeypatch, db)
    body = SignalBulkPropertiesIn(items=[{"signal_id": str(a), "version": 1}], raw_inherit=None)
    with pytest.raises(AppError) as exc:
        await SB.bulk_properties_signals(object(), uuid4(), uuid4(), body, "corr")
    assert exc.value.status == 422 and exc.value.code == "RAW_INHERIT"
    assert db.updates == [] and audit.await_count == 0 and notify.await_count == 0 and emitted == []


@pytest.mark.asyncio
async def test_bulk_properties_denies_mirrored_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    a = uuid4()
    db = _BulkPropsDB({})
    _bulk_props_env(monkeypatch, db)
    monkeypatch.setattr(SB, "assert_not_mirrored_id", _mirror_denied())
    body = SignalBulkPropertiesIn(items=[{"signal_id": str(a), "version": 1}], raw_inherit=False)
    with pytest.raises(AppError) as exc:
        await SB.bulk_properties_signals(object(), uuid4(), uuid4(), body, "corr")
    assert exc.value.status == 403 and exc.value.code == "MIRROR_READ_ONLY"


def test_signal_raw_schemas_default_to_inherit() -> None:
    item = SignalBulkItem(key="temp", name="Temp", data_type="float64")
    assert item.raw_inherit is True
    props = SignalBulkPropertiesIn(items=[{"signal_id": str(uuid4()), "version": 1}], unit="C")
    assert props.raw_inherit is None and "raw_inherit" not in props.model_fields_set
    patch_body = SignalPatch(version=1, display_name="Temp")
    assert patch_body.raw_inherit is None and "raw_inherit" not in patch_body.model_fields_set


# ---------------------------------------------------------------------------
# List/decorate defaults
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_signals_normalizes_missing_and_false_raw_inherit(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = uuid4(), uuid4()
    base = {
        "key": "temp",
        "display_name": "Temp",
        "data_type": "float64",
        "unit": "C",
        "category": "COLLECTED",
        "resource_id": uuid4(),
        "version": 1,
        "expected_interval_ms": 1000,
        "raw_policy_changed_at": None,
        "resource_code": "R",
        "resource_name": "R",
        "path_code": "R",
        "connection_id": None,
        "connection_name": None,
        "connection_protocol": None,
        "connection_status": None,
        "edge_id": None,
        "edge_name": None,
        "address_kind": None,
        "address_json": None,
        "binding_enabled": None,
        "job_interval_ms": None,
    }
    rows = [dict(base, id=a, raw_inherit=None), dict(base, id=b, raw_inherit=False)]
    monkeypatch.setattr(SIG, "fetch_all", AsyncMock(return_value=rows))
    out = await SIG.list_signals(object(), uuid4(), resource_id=None, query=None, limit=10)
    assert [row["raw_inherit"] for row in out] == [True, False]


def test_decorate_local_signal_normalizes_raw_inherit() -> None:
    freshness = SimpleNamespace(stale_after_ms=lambda *_a, **_k: 1000)
    base = {
        "id": uuid4(),
        "data_type": "float64",
        "expected_interval_ms": 1000,
        "job_interval_ms": None,
        "connection_id": None,
    }
    assert ADAPT._decorate_local_signal(dict(base), freshness)["raw_inherit"] is True
    assert ADAPT._decorate_local_signal(dict(base, raw_inherit=False), freshness)["raw_inherit"] is False
