"""Snapshot signal batching must preserve the row-wise import contract."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from factorix.application.replication import catalog_import as ci


@pytest.mark.parametrize("postgres", [False, True])
async def test_snapshot_signal_batches_preserve_identity_and_projection(monkeypatch, postgres):
    tenant_id, installation_id, origin_tenant_id = uuid4(), uuid4(), uuid4()
    parent_id = uuid4()
    signal_ids = [uuid4() for _ in range(4)]
    existing_center_id = uuid4()
    scope = {"tid": tenant_id, "oiid": installation_id, "otid": origin_tenant_id}
    mapped = {("signal", signal_ids[0]): (existing_center_id, 2)}
    identity_batches = []
    projection_batches = []
    delta_updates = []

    async def execute_signal_batch(statement, rows):
        assert postgres and "INSERT INTO replica_signals" in str(statement)
        assert "ON CONFLICT" not in str(statement)
        projection_batches.append(rows)

    async def fetch_one(_session, sql, params):
        if "FROM replica_identity_map" in sql:
            assert {key: params[key] for key in scope} == scope
            assert not postgres or params["kind"] == "resource" or delta_running
            row = mapped.get((params["kind"], params["oid"]))
            return {"center_id": row[0]} if row else None
        assert "FROM replica_catalog_state" in sql
        return {"applied_revision": 5}

    async def fetch_all(_session, sql, params):
        if "JOIN replica_catalog_changes" in sql:
            assert params["tid"] == scope["tid"] and params["oiid"] == scope["oiid"]
            return []
        assert postgres and "kind = 'signal'" in sql
        assert params == {**scope, "oids": identity_batches[-1]}
        return [{"origin_id": oid, "center_id": mapped[("signal", oid)][0]} for oid in reversed(params["oids"])]

    async def execute(_session, sql, params):
        if "INSERT INTO replica_identity_map" in sql:
            assert {key: params[key] for key in scope} == scope
            if "oids" in params:
                assert postgres and "ON CONFLICT" in sql and "DO NOTHING" in sql
                identity_batches.append(params["oids"])
                for oid, revision in zip(params["oids"], params["revisions"], strict=True):
                    mapped.setdefault(("signal", oid), (uuid4(), revision))
            else:
                assert not postgres or params["kind"] == "resource"
                mapped[(params["kind"], params["oid"])] = (params["cid"], params["rev"])
        elif "INSERT INTO replica_signals" in sql:
            assert not postgres
            projection_batches.append([params])
        elif "UPDATE replica_signals SET status = 'ARCHIVED'" in sql:
            delta_updates.append(params["cid"])

    session = SimpleNamespace(execute=execute_signal_batch)
    monkeypatch.setattr(ci, "_is_postgres", lambda _: postgres)
    monkeypatch.setattr(ci, "_sync_tx", _skip_sync_tx)
    monkeypatch.setattr(ci, "_SIGNAL_BATCH_SIZE", 2)
    monkeypatch.setattr(ci, "fetch_one", fetch_one)
    monkeypatch.setattr(ci, "fetch_all", fetch_all)
    monkeypatch.setattr(ci, "execute", execute)
    delta_running = False

    signals = [
        {
            "origin_id": str(oid),
            "origin_resource_id": str(parent_id if i < 3 else uuid4()),
            "key": f"s{i}", "display_name": f"Signal {i}", "data_type": "float64",
            "expected_interval_ms": 500, "version": 3, "history_capable": False,
        }
        for i, oid in enumerate(signal_ids)
    ]
    result = await ci._activate_staged_snapshot(
        session, tenant_id=tenant_id, origin_installation_id=installation_id, origin_tenant_id=origin_tenant_id,
        manifest={"snapshot_id": uuid4(), "catalog_revision": 5},
        chunks=[{"chunk_index": 0, "payload_json": {
            "resources": [{"origin_id": str(parent_id), "type_key": "MACHINE", "code": "M1", "name": "Machine"}],
            "signals": signals,
        }}],
    )
    assert result["applied_revision"] == 5
    assert identity_batches == ([signal_ids[:2], signal_ids[2:]] if postgres else [])
    assert [len(batch) for batch in projection_batches] == ([2, 1] if postgres else [1, 1, 1])
    assert mapped[("signal", signal_ids[0])] == (existing_center_id, 2)
    assert mapped[("signal", signal_ids[-1])][1] == 3  # Unprojected signals still get an identity.
    projected = [row for batch in projection_batches for row in batch]
    assert [row["oid"] for row in projected] == signal_ids[:3]
    for row in projected:
        assert row["cid"] == mapped[("signal", row["oid"])][0]
        assert row["rcid"] == mapped[("resource", parent_id)][0]
        assert (row["tid"], row["oiid"], row["unit"], row["iv"], row["st"], row["ver"], row["hcap"]) == (
            tenant_id, installation_id, None, 500, "ACTIVE", 3, False,
        )

    delta_running = True
    delta = await ci.ingest_catalog_deltas(
        session, peer={"tenant_id": tenant_id, "origin_installation_id": installation_id, "origin_tenant_id": origin_tenant_id},
        body={"from_revision": 6, "to_revision": 6, "changes": [
            {"entity_kind": "signal", "entity_id": str(signal_ids[0]), "operation": "TOMBSTONE", "revision": 6},
        ]},
    )
    assert delta["applied_revision"] == 6
    assert delta_updates == [existing_center_id]


async def _skip_sync_tx(_session, lock_key):
    assert lock_key == 74200302


async def test_retirement_matches_kind_and_related_resource(monkeypatch):
    tenant, installation, origin, oid = uuid4(),uuid4(),uuid4(),uuid4()
    async def fetch(_session,sql,params):
        assert "(m.kind,m.origin_id)" in sql
        assert params["kinds"] == ["resource"] and params["ids"] == [oid]
        return [{"origin_id":oid}]
    monkeypatch.setattr(ci,"fetch_all",fetch)
    refs=ci._related_identities("relation",{"from_origin_id":str(oid)})
    with pytest.raises(ci.AppError) as exc:
        await ci._assert_not_retired(None,tenant,installation,origin,refs)
    assert exc.value.code == "RETIRED_IDENTITY"


async def test_delta_requires_snapshot_even_when_starting_at_revision_one(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(ci, "fetch_one", AsyncMock(return_value=None))
    peer = {"tenant_id": uuid4(), "origin_installation_id": uuid4(), "origin_tenant_id": uuid4()}
    with pytest.raises(ci.AppError) as exc:
        await ci.ingest_catalog_deltas(None, peer=peer, body={"from_revision": 1, "to_revision": 1})
    assert exc.value.code == "CATALOG_SNAPSHOT_REQUIRED"


async def test_catalog_ack_matches_applied_revision():
    from factorix.application.replication.catalog_export import _require_catalog_ack

    _require_catalog_ack({"status": "APPLIED", "applied_revision": 5}, 5)
    _require_catalog_ack({"status": "DUPLICATE_APPLIED", "applied_revision": 6}, 5)
    for reply in (None, {}, {"status": "APPLIED"}, {"status": "STAGED", "applied_revision": 5},
                  {"status": "APPLIED", "applied_revision": 4}):
        with pytest.raises(ci.AppError) as exc:
            _require_catalog_ack(reply, 5)
        assert exc.value.code == "CATALOG_ACK_MISMATCH"
