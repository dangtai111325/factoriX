"""External report disclosure requires a run grant and all current input permissions."""

import asyncio
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from factorix.application.data_api import reports
from factorix.application.integration_access import Grant
from factorix.application.reports import catalog
from factorix.platform.errors import AppError


def run(coro):
    return asyncio.run(coro)


def fixture(monkeypatch, *, kind="signal", scope=None):
    tenant, installation, origin, point, rid = (uuid4() for _ in range(5))
    binding = dict(
        source_id=str(point),
        origin_id=str(origin),
        kind=kind,
        schema_revision=1,
        mode="operational" if kind in {"signal", "model_field"} else None,
        method="sample_mean" if kind in {"signal", "model_field"} else "alarm_summary",
    )
    draft = dict(
        name="Report",
        template_kind="production",
        timezone="UTC",
        scope=scope or {},
        blocks=[dict(id=str(uuid4()), title="KPI", kind="kpi", calculation="value", decimals=1, bindings=[binding])],
    )
    source = dict(origin_id=origin, epoch=1, schema_revision=1, modes={"operational": None})
    proof = catalog.fingerprint({point: source})
    row = dict(
        id=rid,
        template_name="Report",
        template_revision=1,
        version=1,
        status="COMPLETED",
        snapshot=dict(
            template=draft,
            proof=proof,
            range={"from": "2026-01-01T00:00:00Z", "to": "2026-01-02T00:00:00Z", "timezone": "UTC"},
        ),
    )

    async def resolve(*args):
        return {point: source}

    monkeypatch.setattr(catalog, "resolve", resolve)
    access = SimpleNamespace(tenant_id=tenant, installation_id=installation)
    reader = reports.ReportReader(None, access)
    app = SimpleNamespace(
        scope=SimpleNamespace(permissions={"reports.read", "history.read"}, grants={Grant(installation, "report", rid)})
    )
    return reader, app, row, point, source


def test_exact_run_and_all_inputs_are_required(monkeypatch):
    reader, app, row, point, source = fixture(monkeypatch)

    async def allowed(self, app, permission, **kwargs):
        assert permission == "history.read"
        return [{"id": point}]

    monkeypatch.setattr(reports.SignalReader, "_rows", allowed)

    async def artifacts(*args):
        return [{"format": "pdf"}]

    monkeypatch.setattr(reader, "_artifacts", artifacts)
    assert run(reader._visible(row, app)).formats == []
    app.scope.permissions.add("reports.download")
    assert run(reader._visible(row, app)).formats == ["pdf"]
    app.scope.grants.clear()
    assert run(reader._visible(row, app)) is None
    app.scope.grants.add(Grant(reader.access.installation_id, "report", row["id"]))
    app.scope.permissions.remove("history.read")
    assert run(reader._visible(row, app)) is None


def test_revoked_input_and_changed_revision_fail_closed(monkeypatch):
    reader, app, row, point, source = fixture(monkeypatch)

    async def denied(*args, **kwargs):
        return []

    monkeypatch.setattr(reports.SignalReader, "_rows", denied)
    assert run(reader._proof(row, app)) is None

    async def allowed(*args, **kwargs):
        return [{"id": point}]

    monkeypatch.setattr(reports.SignalReader, "_rows", allowed)
    assert run(reader._proof(row, app)) is not None
    source["epoch"] = 2
    assert run(reader._proof(row, app)) is None


def test_journal_and_unproved_scope_never_publish(monkeypatch):
    reader, app, row, *_ = fixture(monkeypatch, kind="alarm_journal")
    assert run(reader._proof(row, app)) is None
    reader, app, row, point, _ = fixture(monkeypatch, scope={"factory_ids": [str(uuid4())]})

    async def allowed(*args, **kwargs):
        return [{"id": point}]

    monkeypatch.setattr(reports.SignalReader, "_rows", allowed)
    assert run(reader._proof(row, app)) is None
    app.scope.permissions.add("assets.read")

    async def denied(*args, **kwargs):
        return []

    monkeypatch.setattr(reports.AssetReader, "_rows", denied)
    assert run(reader._proof(row, app)) is None


def test_model_aggregate_exception_does_not_authorize_report_inputs(monkeypatch):
    reader, app, row, point, _ = fixture(monkeypatch, kind="model_field")

    async def redacted(*args, **kwargs):
        return [{"point_id": point, "aggregate_projection": True}]

    monkeypatch.setattr(reports.ModelReader, "_read", redacted)
    assert run(reader._proof(row, app)) is None


def test_download_checks_integrity_and_rechecks_after_read(monkeypatch):
    reader, app, row, *_ = fixture(monkeypatch)

    async def revalidate(principal):
        return app

    # A separate access object supplies the principal checks.
    reader.access = SimpleNamespace(
        tenant_id=reader.access.tenant_id, installation_id=reader.access.installation_id, revalidate=revalidate
    )
    app.scope.permissions.add("reports.download")
    calls = []

    async def one(*args):
        calls.append(1)
        if len(calls) > 1:
            raise reports.unavailable()
        return SimpleNamespace(formats=["pdf"])

    async def artifact(*args, **kwargs):
        return dict(content=b"pdf", sha256=hashlib.sha256(b"pdf").hexdigest())

    monkeypatch.setattr(reader, "_one", one)
    monkeypatch.setattr(reports, "fetch_one", artifact)
    with pytest.raises(AppError):
        run(reader.download(None, row["id"], "pdf"))
    assert len(calls) == 2

    async def damaged(*args, **kwargs):
        return dict(content=b"pdf", sha256="bad")

    calls.clear()
    monkeypatch.setattr(reports, "fetch_one", damaged)
    with pytest.raises(AppError) as exc:
        run(reader.download(None, row["id"], "pdf"))
    assert exc.value.status == 503


def test_public_report_routes_are_read_only_and_binary_is_not_previewable():
    from factorix.transport.http.data_api_v1 import public_schema, _reads

    paths = public_schema()["paths"]
    for path in ("/reports", "/reports/{run_id}", "/reports/{run_id}/download"):
        assert set(paths[path]) == {"get"}
    assert paths["/reports/{run_id}/download"]["get"]["x-required-permission"] == "reports.download"
    assert not any(
        regex.fullmatch("/reports/00000000-0000-0000-0000-000000000000/download") for _, regex, _, _ in _reads
    )
