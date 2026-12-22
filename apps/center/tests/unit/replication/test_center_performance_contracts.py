"""Center scope, routing projection and starvation regression tests."""

from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from factorix.application.replication import adapters, delivery, live_apply
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveSample


@pytest.mark.asyncio
async def test_inbox_projection_interleaves_backlogs_and_due_retries(monkeypatch):
    # Execute the actual routing query, including the window and both budgets.
    # Payload is intentionally absent from this routing-only fixture.
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE replication_inbox (
            id INTEGER PRIMARY KEY, tenant_id TEXT, origin_installation_id TEXT, state TEXT,
            received_at INTEGER, seq INTEGER, retry_after TEXT
        )""")
        tenant, other, a, b, small = (str(uuid4()) for _ in range(5))
        for tid, edge, age, count in ((tenant, a, 1, 2000), (tenant, b, 2, 700), (tenant, small, 3, 1), (other, a, 4, 2)):
            db.executemany(
                "INSERT INTO replication_inbox VALUES (NULL, ?, ?, ?, ?, ?, NULL)",
                [(tid, edge, state, age, seq) for state in ("RECEIVED", "WAITING_METADATA") for seq in range(count)],
            )
        db.execute("INSERT INTO replication_inbox VALUES (NULL, ?, ?, 'WAITING_METADATA', 0, 0, '2999-01-01')",
                   (tenant, small))
        db.execute("INSERT INTO replication_inbox VALUES (NULL, ?, ?, 'APPLIED', 0, 0, NULL)", (tenant, small))
        selected = {}

        async def route(_session, sql, params):
            result = db.execute(sql, {"now": params["now"].isoformat()})
            assert [col[0] for col in result.description] == ["id", "tenant_id", "origin_installation_id"]
            return result.fetchall()

        async def reload(_session, *, tenant_id, origin_installation_id, row_ids, now):
            key = str(tenant_id), str(origin_installation_id)
            rows = db.execute("SELECT * FROM replication_inbox WHERE id IN (" + ",".join("?" for _ in row_ids) + ")", row_ids)
            counts = Counter()
            for row in rows:
                assert (row["tenant_id"], row["origin_installation_id"]) == key
                assert row["seq"] < (500 if row["state"] == "RECEIVED" else 100)
                counts[row["state"]] += 1
            selected[key] = counts
            return []

        session = SimpleNamespace(commit=AsyncMock())
        monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
        monkeypatch.setattr(delivery, "fetch_all", route)
        monkeypatch.setattr(delivery, "lock_replica_peer", AsyncMock())
        monkeypatch.setattr(delivery, "_sync_tx", AsyncMock())
        monkeypatch.setattr(delivery, "_reload_peer_inbox_rows", reload)
        await delivery.run_center_materializer_cycle(session)
        assert session.commit.await_count == 4
        assert selected[tenant, small] == {"RECEIVED": 1, "WAITING_METADATA": 1}
        assert selected[other, a] == {"RECEIVED": 2, "WAITING_METADATA": 2}
        assert selected[tenant, a] == {"RECEIVED": 499, "WAITING_METADATA": 49}
        assert selected[tenant, b] == {"RECEIVED": 498, "WAITING_METADATA": 48}


@pytest.mark.asyncio
async def test_live_paths_are_reused_only_during_current_locked_frame(monkeypatch):
    resource, root, sid, other = (uuid4() for _ in range(4))
    peer = dict(tenant_id=uuid4(), origin_installation_id=uuid4(), origin_tenant_id=uuid4(),
                peer_trust_id=uuid4(), key_version=3)
    state = dict(applied_revision=17, desired_policy_revision=1, applied_policy_revision=1,
                 export_scope_json={"mode": "ALL"})
    sources = [dict(origin_id=source, center_id=uuid4(), mapped_resource_id=resource,
                    data_type="float64", unit=None) for source in (sid, other)]
    resources = [dict(center_id=resource, origin_id=uuid4(), mapped_parent_id=root),
                 dict(center_id=root, origin_id=uuid4(), mapped_parent_id=None)]
    now = datetime.now(timezone.utc)
    sample = LiveSample(source_kind="signal", source_id=str(sid), source_epoch=4, sample_seq=5,
                        event_uid="event-a", source_time=now, received_time=now,
                        acquired_at=now, value=12.5, quality="GOOD")
    args = dict(peer=peer, catalog_rev=17, policy_rev=1,
                samples=[sample, replace(sample, source_id=str(other), event_uid="event-b")])
    chain = Mock(wraps=live_apply._origin_resource_chain)
    read = AsyncMock(side_effect=[sources, resources] * 4)
    monkeypatch.setattr(live_apply, "_origin_resource_chain", chain)
    monkeypatch.setattr(live_apply, "fetch_all", read)
    monkeypatch.setattr(live_apply, "fetch_one", AsyncMock(side_effect=[state, None, {"current_epoch": 4}] * 4))
    authorized = await live_apply.authorize_live_samples(None, **args)
    assert [entry[0] for entry in authorized] == [source["center_id"] for source in sources]
    chain.assert_called_once()
    assert "FOR SHARE" in read.await_args.args[1]
    state["export_scope_json"]["denied_signal_ids"] = [str(other)]
    with pytest.raises(AppError) as denied:
        await live_apply.authorize_live_samples(None, **args)
    assert denied.value.code == "LIVE_SOURCE_NOT_AUTHORIZED" and chain.call_count == 2
    state["export_scope_json"].clear()
    for missing_or_cycle in (uuid4(), resource):
        resources[1]["mapped_parent_id"] = missing_or_cycle
        with pytest.raises(AppError) as changed:
            await live_apply.authorize_live_samples(None, **args)
        assert changed.value.code == "LIVE_RESOURCE_SCOPE_CHANGED"


@pytest.mark.asyncio
async def test_signal_bindings_preserve_authorized_ids_origin_and_precedence(monkeypatch):
    tenant, origin, shared, denied = (uuid4() for _ in range(4))
    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={shared: True, denied: None}))
    monkeypatch.setattr(adapters, "_safe_one", AsyncMock(return_value={"count": 1}))
    read = AsyncMock(return_value=[])
    monkeypatch.setattr(adapters, "_safe_all", read)
    await adapters._query_replica_signals_page(
        None, tenant, resource_id=None, query=None, origin_installation_id=str(origin), limit=50, offset=0,
    )
    _, sql, params = read.await_args.args
    assert params["shared"] == [shared] and params["tid"] == tenant and params["oiid"] == origin
    assert "rs.origin_id" in sql.split("FROM replica_signals")[0]
    assert "LATERAL" not in sql
    assert "DISTINCT ON (rel.tenant_id, rel.origin_installation_id, rel.mapped_from_id)" in sql
    assert "rs.center_id=ANY(CAST(:shared AS uuid[]))" in sql
    assert "rel.tenant_id = :tid" in sql and "bind.mapped_from_id = rs.center_id" in sql
    assert "rel.valid_from DESC NULLS LAST, rel.origin_id ASC" in sql
    assert "rel.valid_to IS NULL OR rel.valid_to > now()" in sql
    assert "bind.origin_installation_id = rs.origin_installation_id" in sql
    assert "c_center.origin_installation_id=rs.origin_installation_id" in sql
    assert "c_center.accessible = TRUE" in sql and "c_center.status='ACTIVE'" in sql
