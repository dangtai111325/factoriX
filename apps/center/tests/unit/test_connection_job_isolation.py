"""Connection changes invalidate sessions without overwriting structured Job settings."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.collector import collection_jobs, connections
from factorix.application.collector.schemas import ConnectionPatch
from factorix.application.replication import catalog_export
from factorix.transport.http.routers import connections as job_routes


@pytest.mark.parametrize("protocol,expected", [
    ("siemens_s7", [(2, 4, 3500, 1000), (2, 6, 8500, 2500)]),
    ("modbus_tcp", [(2, 5, 1200, 750), (2, 7, 1200, 750)]),
])
async def test_connection_patch_preserves_structured_job_fields(monkeypatch, protocol, expected):
    tenant, actor, connection_id = uuid4(), uuid4(), uuid4()
    first, sibling = uuid4(), uuid4()
    session = object()
    current = {"version": 1, "status": "ACTIVE", "protocol": protocol, "name": "Receiver", "config_json": {}}
    monkeypatch.setattr(connections, "_connection_row", AsyncMock(return_value=current))
    monkeypatch.setattr(connections, "execute_rowcount", AsyncMock(return_value=1))
    monkeypatch.setattr(connections, "get_connection", AsyncMock(return_value={}))
    monkeypatch.setattr(connections, "fetch_one", AsyncMock(return_value=None))
    monkeypatch.setattr(connections, "audit", AsyncMock())
    monkeypatch.setattr(connections, "_notify_config_changed", AsyncMock())
    monkeypatch.setattr(catalog_export, "emit_catalog_change_safely", AsyncMock())
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE acquisition_jobs (id, connection_id, config_revision, version, timeout_ms, interval_ms)")
        initial = [(first, 4, 3500, 1000), (sibling, 6, 8500, 2500)]
        db.executemany("INSERT INTO acquisition_jobs VALUES (?, ?, 1, ?, ?, ?)", [(str(k), str(connection_id), v, t, i) for k, v, t, i in initial])

        async def execute_jobs(_session, statement, params):
            db.execute(statement, {k: str(v) if k == "connection_id" else v for k, v in params.items()})

        monkeypatch.setattr(connections, "execute", execute_jobs)
        config = {"host": "plc.test", "port": 502, "timeout_ms": 1200, "interval_ms": 750}
        if protocol == "siemens_s7":
            config.update(port=102, plc_family="S7-300")
        await connections.patch_connection(
            session, tenant, actor, connection_id,
            ConnectionPatch(version=1, config=config),
            data_key="", correlation_id="job-isolation",
        )
        assert db.execute("SELECT config_revision, version, timeout_ms, interval_ms FROM acquisition_jobs ORDER BY rowid").fetchall() == expected
        if protocol == "siemens_s7":
            rev, version, timeout_ms, interval_ms = expected[0]
            monkeypatch.setattr(job_routes, "_ids", lambda _principal: (tenant, actor))
            monkeypatch.setattr(collection_jobs, "_locked_job", AsyncMock(return_value={
                "id": first, "connection_id": connection_id, "name": "Default Job", "mode": "POLL", "version": version,
                "timeout_ms": timeout_ms, "interval_ms": interval_ms, "enabled": True, "source_config_json": {}, "protocol": protocol,
            }))
            monkeypatch.setattr(collection_jobs, "fetch_one", AsyncMock(side_effect=[None, {"id": first, "version": version + 1, "config_revision": rev + 1}]))
            monkeypatch.setattr(collection_jobs, "notify_config_changed", AsyncMock())
            result = await job_routes.patch_job(str(first), job_routes.JobPatch(version=initial[0][1], interval_ms=1500), {}, session, {})
            assert result["version"] == initial[0][1] + 1
            assert collection_jobs.fetch_one.await_args.args[2]["interval_ms"] == 1500
