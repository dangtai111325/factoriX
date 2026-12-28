"""Phase 3 Gate G3 tests: export allowlists/redaction, immutable identity mapping, delta gap handling, mounts & read-only guard."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from factorix.application.replication import (
    assert_not_mirrored_id,
    attach_or_move_mount,
    build_catalog_snapshot,
    detach_mount,
    ingest_catalog_deltas,
    ingest_catalog_snapshot_chunk,
)
from factorix.application.replication import catalog_export as ce
from factorix.application.replication import catalog_import as ci
from factorix.application.replication import mounts as mnt
from factorix.platform.errors import AppError


async def _val(v: Any) -> Any:
    return v


async def test_catalog_export_redacts_secrets_drafts_and_enforces_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    inst_id = uuid4()
    rt_id = uuid4()
    res_allowed = uuid4()
    res_denied = uuid4()
    sig_ok = uuid4()
    sig_denied = uuid4()
    mod_id = uuid4()

    async def fake_fetch_one(_s: Any, _sql: str, _p: Any) -> dict[str, Any]:
        return {"max_rev": 3, "high_water": 10}

    async def fake_fetch_all(_s: Any, sql: str, _p: Any) -> list[dict[str, Any]]:
        if "FROM resource_types" in sql:
            return [{"id": rt_id, "key": "MACHINE", "name": "Machine", "category": "ASSET", "schema_json": {}, "revision": 1}]
        if "FROM resources" in sql:
            return [
                {"id": res_allowed, "type_id": rt_id, "code": "M1", "name": "CNC-01", "description": "Visible", "status": "ACTIVE", "version": 1},
                {"id": res_denied, "type_id": rt_id, "code": "M2", "name": "Private Area", "description": "Secret", "status": "ACTIVE", "version": 1},
            ]
        if "FROM resource_relations" in sql:
            return [{"id": uuid4(), "from_id": res_allowed, "to_id": res_denied, "relation_code": "CONTAINS", "valid_from": None, "valid_to": None}]
        if "FROM connections" in sql:
            return [{"id": uuid4(), "name": "PLC-1", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "last_success_at": None, "version": 1}]
        if "FROM signal_definitions" in sql:
            return [
                {"id": sig_ok, "resource_id": res_allowed, "key": "temp", "display_name": "Temperature", "data_type": "float64", "unit": "C", "expected_interval_ms": 1000, "status": "ACTIVE", "version": 1},
                {"id": sig_denied, "resource_id": res_allowed, "key": "pin", "display_name": "SecretPin", "data_type": "string", "unit": None, "expected_interval_ms": 1000, "status": "ACTIVE", "version": 1},
            ]
        if "FROM output_groups" in sql:
            return [
                {
                    "id": mod_id,
                    "resource_id": res_allowed,
                    "name": "TelemetryModel",
                    "status": "ACTIVE",
                    "version": 1,
                    "spec_json": {
                        "schema_version": 2,
                        "constants": {"api_secret": "do-not-export"},
                        "fields": [
                            {"path": "state", "data_type": "bool"},
                            {"path": "inspection.private", "data_type": "string"},
                        ],
                    },
                }
            ]
        if "FROM dashboards" in sql:
            return [{"id": uuid4(), "name": "Shopfloor", "description": "", "published_revision": 2, "document_json": {"assets": [{"url": "/local/ok.png"}, {"url": "https://evil.example/x.js"}]}}]
        return []

    monkeypatch.setattr(ce, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(ce, "fetch_all", fake_fetch_all)

    snap = await build_catalog_snapshot(
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tenant_id,
        origin_installation_id=inst_id,
        export_scope={
            "mode": "ALL",
            "denied_resource_ids": [str(res_denied)],
            "denied_signal_ids": [str(sig_denied)],
            "denied_field_paths": ["inspection.private"],
        },
    )
    chunk = snap["chunks"][0]["payload"]
    raw_text = ce.canonical_json(snap)
    assert "Private Area" not in raw_text
    assert "SecretPin" not in raw_text
    assert "do-not-export" not in raw_text
    assert "inspection.private" not in raw_text
    assert "evil.example" not in raw_text
    assert len(chunk["resources"]) == 1 and chunk["resources"][0]["code"] == "M1"
    assert len(chunk["signals"]) == 1 and chunk["signals"][0]["key"] == "temp"
    assert chunk["omitted_relations_count"] == 1
    assert len(chunk["models"][0]["fields"]) == 1


async def test_snapshot_activation_dual_origins_duplicate_codes_and_delta_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    center_tenant = uuid4()
    edge_a_inst = uuid4()
    edge_a_tenant = uuid4()
    edge_b_inst = uuid4()
    edge_b_tenant = uuid4()

    state: dict[str, Any] = {
        "id_map": {},
        "staging": {},
        "cat_state": {},
        "resources": {},
        "signals": {},
        "tables": [],
        "payload_reads": [],
    }

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "FROM replica_catalog_staging" in sql:
            scope = (str(params["tid"]), str(params["oiid"]), str(params["sid"]))
            if "COUNT(*)" in sql:
                assert "payload_json" not in sql
                matching = [
                    (index, row["chunk_count"])
                    for (*key, index), row in state["staging"].items()
                    if tuple(key) == scope
                ]
                return {
                    "staged_chunks": len(matching),
                    "matching_chunks": sum(index < params["ccount"] == count for index, count in matching),
                }
            return state["staging"].get((*scope, params["cidx"]))
        if "FROM replica_identity_map" in sql and "kind = :kind" in sql:
            k = (str(params["oiid"]), params["kind"], str(params["oid"]))
            cid = state["id_map"].get(k)
            return {"center_id": cid} if cid else None
        if "FROM replica_identity_map" in sql and "center_id = :cid" in sql:
            for (oiid, kind, _), cid in state["id_map"].items():
                if str(cid) == str(params["cid"]):
                    return {"kind": kind, "origin_installation_id": oiid}
            return None
        if "FROM replica_catalog_state" in sql:
            return state["cat_state"].get(str(params["oiid"]))
        return None

    async def fake_fetch_all(_s: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM replica_catalog_staging" in sql:
            import json

            scope = (str(params["tid"]), str(params["oiid"]), str(params["sid"]))
            state["payload_reads"].append(scope)
            rows = [
                {"chunk_index": k[3], "manifest_json": json.loads(v["manifest_json"]), "payload_json": json.loads(v["payload_json"])}
                for k, v in state["staging"].items()
                if k[:3] == scope
            ]
            return sorted(rows, key=lambda r: r["chunk_index"])
        return []

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        if "INSERT INTO replica_catalog_staging" in sql:
            k = (str(params["tid"]), str(params["oiid"]), str(params["sid"]), params["cidx"])
            state["staging"][k] = {
                "chunk_hash": params["chash"], "chunk_count": params["ccount"], "manifest_json": params["manifest"], "payload_json": params["payload"]
            }
        elif "INSERT INTO replica_identity_map" in sql:
            state["id_map"][(str(params["oiid"]), params["kind"], str(params["oid"]))] = params["cid"]
        elif "INSERT INTO replica_resources" in sql:
            state["resources"][str(params["cid"])] = {**params}
        elif "UPDATE replica_resources" in sql and "TOMBSTONE" not in sql and "accessible = FALSE" in sql:
            r = state["resources"].get(str(params["cid"]))
            if r:
                r["accessible"] = False
                r["st"] = "ARCHIVED"
        elif "INSERT INTO replica_catalog_state" in sql:
            state["cat_state"][str(params["oiid"])] = {"applied_revision": params["crev"]}
        elif "UPDATE replica_catalog_state" in sql:
            state["cat_state"][str(params["oiid"])] = {"applied_revision": params["rev"]}
        elif "DELETE FROM replica_catalog_staging" in sql:
            scope = (str(params["tid"]), str(params["oiid"]), str(params["sid"]))
            state["staging"] = {k: v for k, v in state["staging"].items() if k[:3] != scope}

    monkeypatch.setattr(ci, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(ci, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(ci, "execute", fake_execute)
    monkeypatch.setattr(mnt, "fetch_one", fake_fetch_one)

    shared_origin_res_id = uuid4()
    payload_a = {"resource_types": [], "resources": [{"origin_id": str(shared_origin_res_id), "origin_type_id": str(uuid4()), "origin_parent_id": None, "type_key": "MACHINE", "code": "CNC-01", "name": "CNC-01", "description": "Edge A", "status": "ACTIVE", "revision": 1}], "relations": [], "connections": [], "signals": [], "models": [], "dashboards": [], "storage_inventory": []}
    payload_b = {"resource_types": [], "resources": [{"origin_id": str(shared_origin_res_id), "origin_type_id": str(uuid4()), "origin_parent_id": None, "type_key": "MACHINE", "code": "CNC-01", "name": "CNC-01", "description": "Edge B", "status": "ACTIVE", "revision": 1}], "relations": [], "connections": [], "signals": [], "models": [], "dashboards": [], "storage_inventory": []}

    snap_a = {"manifest": {"snapshot_id": str(uuid4()), "catalog_revision": 1, "chunk_count": 1, "counts_by_kind": {"resources": 1}, "content_hash": ce.canonical_hash([payload_a])}, "chunk_index": 0, "chunk_hash": ce.canonical_hash(payload_a), "payload": payload_a}
    snap_b = {"manifest": {"snapshot_id": str(uuid4()), "catalog_revision": 1, "chunk_count": 1, "counts_by_kind": {"resources": 1}, "content_hash": ce.canonical_hash([payload_b])}, "chunk_index": 0, "chunk_hash": ce.canonical_hash(payload_b), "payload": payload_b}

    # Bad hash rejected
    bad_chunk = {**snap_a, "chunk_hash": "0" * 64}
    with pytest.raises(AppError) as bad_exc:
        await ingest_catalog_snapshot_chunk(SimpleNamespace(), peer={"tenant_id": center_tenant, "origin_installation_id": edge_a_inst, "origin_tenant_id": edge_a_tenant}, body=bad_chunk)  # type: ignore[arg-type]
    assert bad_exc.value.code == "CHUNK_HASH_MISMATCH"

    # Finish Edge A out of order; retries and another origin cannot complete its staging.
    peer_a = {"tenant_id": center_tenant, "origin_installation_id": edge_a_inst, "origin_tenant_id": edge_a_tenant}
    peer_b = {"tenant_id": center_tenant, "origin_installation_id": edge_b_inst, "origin_tenant_id": edge_b_tenant}
    session = SimpleNamespace()
    empty_payload: dict[str, Any] = {}
    manifest_a = {**snap_a["manifest"], "chunk_count": 2, "content_hash": ce.canonical_hash([empty_payload, payload_a])}
    chunk_one = {**snap_a, "manifest": manifest_a, "chunk_index": 1}
    chunk_zero = {**chunk_one, "chunk_index": 0, "payload": empty_payload, "chunk_hash": ce.canonical_hash(empty_payload)}
    expected_staged = {"status": "STAGED", "staged_chunks": 1, "chunk_count": 2}
    assert await ingest_catalog_snapshot_chunk(session, peer=peer_a, body=chunk_one) == expected_staged
    assert await ingest_catalog_snapshot_chunk(session, peer=peer_a, body=chunk_one) == expected_staged
    with pytest.raises(AppError) as conflicting_hash:
        await ingest_catalog_snapshot_chunk(session, peer=peer_a, body={**chunk_zero, "chunk_index": 1})
    assert conflicting_hash.value.code == "CHUNK_HASH_MISMATCH"
    with pytest.raises(AppError) as bad_index:
        await ingest_catalog_snapshot_chunk(session, peer=peer_a, body={**chunk_zero, "chunk_index": 2})
    assert bad_index.value.code == "CHUNK_INDEX_OUT_OF_RANGE"
    # A duplicate cannot reinterpret an already-staged chunk with a different count.
    with pytest.raises(AppError) as wrong_count:
        await ingest_catalog_snapshot_chunk(session, peer=peer_a, body={**chunk_one, "manifest": {**manifest_a, "chunk_count": 3}})
    assert wrong_count.value.code == "CHUNK_COUNT_MISMATCH"
    assert not state["payload_reads"] and not state["resources"]

    snap_b["manifest"]["snapshot_id"] = snap_a["manifest"]["snapshot_id"]
    res_b = await ingest_catalog_snapshot_chunk(session, peer=peer_b, body=snap_b)
    assert res_b["status"] == "APPLIED"
    assert len(state["payload_reads"]) == 1 and len(state["staging"]) == 1
    res_a = await ingest_catalog_snapshot_chunk(session, peer=peer_a, body=chunk_zero)
    assert res_a["status"] == "APPLIED"
    assert len(state["payload_reads"]) == 2 and not state["staging"]
    cid_a = state["id_map"][(str(edge_a_inst), "resource", str(shared_origin_res_id))]
    cid_b = state["id_map"][(str(edge_b_inst), "resource", str(shared_origin_res_id))]
    assert cid_a != cid_b

    # Mirrored ID guard raises 403 MIRROR_READ_ONLY
    with pytest.raises(AppError) as ro:
        await assert_not_mirrored_id(SimpleNamespace(), center_tenant, cid_a)  # type: ignore[arg-type]
    assert ro.value.status == 403 and ro.value.code == "MIRROR_READ_ONLY"

    # Out-of-order delta returns 409 EXPECTED_REVISION
    with pytest.raises(AppError) as gap:
        await ingest_catalog_deltas(
            SimpleNamespace(),  # type: ignore[arg-type]
            peer={"tenant_id": center_tenant, "origin_installation_id": edge_a_inst, "origin_tenant_id": edge_a_tenant},
            body={"from_revision": 3, "to_revision": 3, "changes": []},
        )
    assert gap.value.status == 409 and gap.value.code == "EXPECTED_REVISION"

    # In-order delta R2 renames + TOMBSTONE marks inaccessible
    delta_ok = await ingest_catalog_deltas(
        SimpleNamespace(),  # type: ignore[arg-type]
        peer={"tenant_id": center_tenant, "origin_installation_id": edge_a_inst, "origin_tenant_id": edge_a_tenant},
        body={"from_revision": 2, "to_revision": 2, "changes": [{"revision": 2, "entity_kind": "resource", "entity_id": str(shared_origin_res_id), "operation": "TOMBSTONE", "payload": {}}]},
    )
    assert delta_ok["applied_revision"] == 2
    assert state["resources"][str(cid_a)]["accessible"] is False


async def test_mount_move_and_detach_preserve_ids_and_reject_mirror_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    fleet_id = uuid4()
    origin_inst, origin_tenant = uuid4(), uuid4()
    center_parent = uuid4()
    mirrored_parent = uuid4()

    mount_row: dict[str, Any] | None = None

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "FROM fleet_installations" in sql:
            return {"id": fleet_id, "origin_installation_id": origin_inst, "origin_tenant_id": origin_tenant, "enrollment_state": "CONFIRMED", "label": "Edge 1", "link_status": "ONLINE"}
        if "FROM replica_identity_map" in sql:
            if str(params["cid"]) == str(mirrored_parent):
                return {"kind": "resource", "origin_installation_id": origin_inst}
            return None
        if "FROM resources WHERE id" in sql:
            return {"id": center_parent, "status": "ACTIVE"}
        if "FROM edge_mounts" in sql:
            return mount_row
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        nonlocal mount_row
        if "INSERT INTO edge_mounts" in sql:
            mount_row = {
                "id": params["id"],
                "fleet_installation_id": fleet_id,
                "origin_installation_id": origin_inst,
                "edge_label": "Edge 1",
                "link_status": "ONLINE",
                "origin_root_id": None,
                "origin_root_name": None,
                "center_parent_id": params["cpid"],
                "center_parent_name": "Plant",
                "alias": params["alias"],
                "status": "ACTIVE",
                "version": 1,
                "updated_at": datetime.now(timezone.utc),
            }
        elif "UPDATE edge_mounts SET status = 'DETACHED'" in sql and mount_row:
            mount_row["status"] = "DETACHED"
            mount_row["center_parent_id"] = None
            mount_row["version"] += 1
        elif "UPDATE edge_mounts" in sql and mount_row:
            mount_row["center_parent_id"] = params["cpid"]
            mount_row["alias"] = params["alias"]
            mount_row["status"] = "ACTIVE"
            mount_row["version"] += 1

    async def fake_list_mounts(_s: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
        del tenant_id
        return [{**mount_row, "id": str(mount_row["id"]), "fleet_installation_id": str(fleet_id), "origin_installation_id": str(origin_inst), "center_parent_id": str(mount_row["center_parent_id"]) if mount_row["center_parent_id"] else None}] if mount_row else []

    monkeypatch.setattr(mnt, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(mnt, "execute", fake_execute)
    monkeypatch.setattr(mnt, "audit", lambda *_a, **_kw: _val(None))
    monkeypatch.setattr(mnt, "list_mounts", fake_list_mounts)

    with pytest.raises(AppError) as bad_parent:
        await attach_or_move_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id, center_parent_id=mirrored_parent)  # type: ignore[arg-type]
    assert bad_parent.value.status == 403 and bad_parent.value.code == "MIRROR_READ_ONLY"

    attached = await attach_or_move_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id, center_parent_id=center_parent, alias="Line A")  # type: ignore[arg-type]
    assert attached["status"] == "ACTIVE" and attached["alias"] == "Line A"

    detached = await detach_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id)  # type: ignore[arg-type]
    assert detached["status"] == "DETACHED"


async def test_revoked_edge_tabs_and_mounted_tree_hide_last_known_data(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, fleet_id, origin_inst = uuid4(), uuid4(), uuid4()

    async def fake_fetch_one(_s: Any, _sql: str, _params: dict[str, Any]) -> dict[str, Any]:
        return {"origin_installation_id": origin_inst, "label": "Node Beta", "link_status": "REVOKED", "last_seen_at": None, "enrollment_state": "REVOKED"}

    async def fail_fetch_all(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise AssertionError("revoked Edge scope must not query replica tables")

    monkeypatch.setattr(mnt, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(mnt, "fetch_all", fail_fetch_all)
    tabs = await mnt.get_edge_mirror_tabs(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id)  # type: ignore[arg-type]
    assert tabs["link_status"] == "REVOKED" and tabs["catalog_revision"] == 0
    for key in ("resources", "connections", "signals", "models", "dashboards", "storage"):
        assert tabs[key] == []

    async def fake_list_mounts(_s: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
        del tenant_id
        return [
            {"id": "m-active", "status": "ACTIVE", "enrollment_state": "CONFIRMED", "link_status": "ONLINE"},
            {"id": "m-revoked", "status": "ACTIVE", "enrollment_state": "REVOKED", "link_status": "REVOKED"},
        ]

    async def fake_rows(_s: Any, _tid: UUID) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(mnt, "list_mounts", fake_list_mounts)
    monkeypatch.setattr(mnt, "load_mounted_resource_rows", fake_rows)
    tree = await mnt.get_mounted_factory_tree(SimpleNamespace(), tenant_id=tenant_id)  # type: ignore[arg-type]
    assert [m["id"] for m in tree["mounts"]] == ["m-active"]


async def test_mounted_rows_filter_orphans_and_cyclic_paths_without_promotion_or_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, mount_id, fleet_id, origin_inst, parent, site_id, removed_parent = (uuid4() for _ in range(7))
    root_c, child_c, orphan_c, orphan_child_c, cyc_a, cyc_b, cyc_child_c, self_cyc_c, type_id = (uuid4() for _ in range(9))
    now = datetime.now(timezone.utc)
    mounts_rows = [{"mount_id": mount_id, "fleet_installation_id": fleet_id, "origin_installation_id": origin_inst, "origin_root_id": None, "center_parent_id": parent, "mount_alias": None, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now, "center_parent_exists": parent, "center_parent_site_id": site_id, "center_parent_path_code": "GROUP", "center_parent_name": "Operations"}]

    def row(cid: UUID, pid: Any, code: str) -> dict[str, Any]:
        return {"center_id": cid, "origin_id": uuid4(), "mapped_parent_id": pid, "mapped_type_id": type_id, "type_key": "machine", "code": code, "name": code, "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now}

    resource_rows = [
        row(root_c, None, "R"),
        row(child_c, root_c, "C"),
        row(orphan_c, removed_parent, "O"),
        row(orphan_child_c, orphan_c, "OC"),
        row(cyc_a, cyc_b, "A"),
        row(cyc_b, cyc_a, "B"),
        row(cyc_child_c, cyc_b, "D"),
        row(self_cyc_c, self_cyc_c, "S"),
    ]

    async def fake_fetch_all(_s: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM edge_mounts em" in sql:
            return mounts_rows
        if "FROM replica_resources rr" in sql:
            return resource_rows
        if "FROM replica_types" in sql:
            return [{"center_id": type_id, "origin_id": uuid4(), "origin_installation_id": origin_inst, "key": "machine", "name": "Machine", "category": "ASSET"}]
        return []

    monkeypatch.setattr(mnt, "fetch_all", fake_fetch_all)
    rows = await mnt.load_mounted_resource_rows(SimpleNamespace(), tenant_id)  # type: ignore[arg-type]
    by_id = {item["id"]: item for item in rows}
    assert set(by_id) == {str(root_c), str(child_c)}
    assert by_id[str(root_c)]["parent_id"] == str(parent) and by_id[str(root_c)]["is_mount_root"] is True
    assert by_id[str(child_c)]["parent_id"] == str(root_c) and by_id[str(child_c)]["is_mount_root"] is False
    assert by_id[str(child_c)]["path_code"] == "GROUP/R/C"

    # An explicit root that is part of a stored cycle is filtered, not silently re-rooted.
    mounts_rows[0]["origin_root_id"] = cyc_a
    filtered = await mnt.load_mounted_resource_rows(SimpleNamespace(), tenant_id)  # type: ignore[arg-type]
    assert filtered == []


async def test_mount_root_guards_exact_identity_catalog_version_and_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, fleet_id, origin_inst, origin_tenant = uuid4(), uuid4(), uuid4(), uuid4()
    center_parent, root_center, root_origin = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    state: dict[str, Any] = {
        "fleet_origin_tenant": origin_tenant,
        "catalog": {"applied_revision": 4, "scope_revision": 2},
        "root": {"center_id": root_center, "origin_id": root_origin, "status": "ACTIVE", "accessible": True},
        "parent": {"id": center_parent, "status": "ACTIVE", "archived_at": None, "site_id": uuid4(), "path_code": "GROUP", "name": "Operations"},
        "mount": None,
        "root_query": None,
        "executed": [],
        "audits": [],
    }

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> Any:
        if "FROM fleet_installations" in sql:
            return {
                "id": fleet_id,
                "origin_installation_id": origin_inst,
                "origin_tenant_id": state["fleet_origin_tenant"],
                "enrollment_state": "CONFIRMED",
                "label": "Node Alpha",
                "link_status": "ONLINE",
                "last_seen_at": now,
            }
        if "FROM replica_identity_map" in sql:
            assert params["cid"] == center_parent
            return None
        if "JOIN replica_identity_map m" in sql:
            state["root_query"] = dict(params)
            if params["otid"] != origin_tenant:
                return None
            return dict(state["root"]) if str(params["oid"]) in {str(root_center), str(root_origin)} else None
        if "FROM resources WHERE id" in sql:
            return dict(state["parent"])
        if "FROM replica_catalog_state" in sql:
            return dict(state["catalog"])
        if "FROM edge_mounts" in sql:
            return state["mount"]
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        state["executed"].append((sql, params))
        if "INSERT INTO edge_mounts" in sql:
            state["mount"] = {
                "id": params["id"],
                "fleet_installation_id": fleet_id,
                "origin_installation_id": origin_inst,
                "origin_root_id": params["oroot"],
                "center_parent_id": params["cpid"],
                "alias": params["alias"],
                "status": "ACTIVE",
                "version": 1,
                "updated_at": now,
            }

    async def fake_audit(*_args: Any, **kwargs: Any) -> None:
        state["audits"].append(kwargs)

    async def fake_list_mounts(_s: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
        del tenant_id
        m = state["mount"]
        return [{
            "id": str(m["id"]),
            "fleet_installation_id": str(fleet_id),
            "origin_installation_id": str(origin_inst),
            "origin_root_id": str(m["origin_root_id"]) if m["origin_root_id"] else None,
            "center_parent_id": str(m["center_parent_id"]) if m["center_parent_id"] else None,
            "alias": m["alias"],
            "status": m["status"],
            "version": m["version"],
        }]

    monkeypatch.setattr(mnt, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(mnt, "execute", fake_execute)
    monkeypatch.setattr(mnt, "audit", fake_audit)
    monkeypatch.setattr(mnt, "list_mounts", fake_list_mounts)

    with pytest.raises(AppError) as stale:
        await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=3)  # type: ignore[arg-type]
    assert stale.value.status == 409 and stale.value.code == "EXPECTED_REVISION"
    assert state["root_query"] is None and not state["executed"]

    state["root"]["status"] = "ARCHIVED"
    with pytest.raises(AppError) as archived_root:
        await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=4)  # type: ignore[arg-type]
    assert archived_root.value.status == 409 and archived_root.value.code == "SCOPE_CONFLICT"
    state["root"]["status"] = "ACTIVE"

    state["fleet_origin_tenant"] = uuid4()
    with pytest.raises(AppError) as foreign_tenant:
        await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=4)  # type: ignore[arg-type]
    assert foreign_tenant.value.code == "SCOPE_CONFLICT"
    state["fleet_origin_tenant"] = origin_tenant

    state["parent"]["archived_at"] = now
    with pytest.raises(AppError) as archived_parent:
        await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center)  # type: ignore[arg-type]
    assert archived_parent.value.status == 404 and archived_parent.value.code == "PARENT_NOT_FOUND"
    state["parent"]["archived_at"] = None

    with pytest.raises(AppError) as stale_attach:
        await attach_or_move_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=3)  # type: ignore[arg-type]
    assert stale_attach.value.code == "EXPECTED_REVISION" and not state["executed"]

    with pytest.raises(AppError) as stale_scope:
        await attach_or_move_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=4, expected_scope_revision=1)
    assert stale_scope.value.code == "SCOPE_CONFLICT" and not state["executed"]

    attached = await attach_or_move_mount(SimpleNamespace(), tenant_id=tenant_id, actor_id=uuid4(), fleet_id=fleet_id, center_parent_id=center_parent, origin_root_id=root_center, expected_catalog_revision=4, expected_scope_revision=2)  # type: ignore[arg-type]
    assert attached["origin_root_id"] == str(root_origin)
    assert state["mount"]["origin_root_id"] == root_origin
    assert state["audits"][-1]["after"]["origin_root_id"] == str(root_origin)


async def test_mount_preview_read_only_projects_explicit_root_and_reports_catalog_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, fleet_id, origin_inst, origin_tenant = uuid4(), uuid4(), uuid4(), uuid4()
    parent, site_id, type_id = uuid4(), uuid4(), uuid4()
    root_c, root_o, child_c, child_o, sibling_c, sibling_o = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    origin_rows = [
        {"center_id": root_c, "origin_id": root_o, "mapped_parent_id": uuid4(), "mapped_type_id": type_id, "type_key": "plant", "code": "PLANT-A", "name": "Plant Alpha", "description": "", "status": "ACTIVE", "revision": 2, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now},
        {"center_id": child_c, "origin_id": child_o, "mapped_parent_id": root_c, "mapped_type_id": type_id, "type_key": "line", "code": "L1", "name": "Line 1", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now},
        {"center_id": sibling_c, "origin_id": sibling_o, "mapped_parent_id": None, "mapped_type_id": type_id, "type_key": "plant", "code": "PLANT-B", "name": "Sibling factory", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now},
    ]

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> Any:
        if "FROM fleet_installations" in sql:
            return {"id": fleet_id, "origin_installation_id": origin_inst, "origin_tenant_id": origin_tenant, "enrollment_state": "CONFIRMED", "label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now}
        if "FROM replica_identity_map" in sql:
            return None
        if "JOIN replica_identity_map m" in sql:
            return {"center_id": root_c, "origin_id": root_o, "status": "ACTIVE", "accessible": True} if params["otid"] == origin_tenant and params["oid"] == root_c else None
        if "FROM resources WHERE id" in sql:
            return {"id": parent, "status": "ACTIVE", "archived_at": None, "site_id": site_id, "path_code": "GROUP", "name": "Operations"}
        if "FROM replica_catalog_state" in sql:
            return {"applied_revision": 7, "scope_revision": 2}
        return None

    async def fake_fetch_all(_s: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM replica_resources rr" in sql:
            return [dict(row) for row in origin_rows]
        if "FROM replica_types" in sql:
            return [{"center_id": type_id, "origin_id": uuid4(), "origin_installation_id": origin_inst, "key": "plant", "name": "Plant", "category": "ASSET"}]
        raise AssertionError(f"unexpected query: {sql}")

    async def no_write(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("preview_mount must not write or audit")

    monkeypatch.setattr(mnt, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(mnt, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(mnt, "execute", no_write)
    monkeypatch.setattr(mnt, "audit", no_write)

    preview = await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=parent, origin_root_id=root_c, expected_catalog_revision=7)  # type: ignore[arg-type]
    assert preview["preview"] is True
    assert preview["origin_root_id"] == str(root_o) and preview["origin_root_center_id"] == str(root_c)
    assert preview["center_parent_id"] == str(parent)
    assert preview["catalog_revision"] == 7 and preview["scope_revision"] == 2
    assert preview["origin_resource_count"] == 3 and preview["projected_resource_count"] == 2
    # The projection is sorted by code, not by depth. The child sorts before its parent.
    assert [row["id"] for row in preview["resources"]] == [str(child_c), str(root_c)]
    by_id = {row["id"]: row for row in preview["resources"]}
    assert by_id[str(root_c)]["parent_id"] == str(parent) and by_id[str(root_c)]["is_mount_root"] is True
    assert by_id[str(root_c)]["path_code"] == "GROUP/PLANT-A" and by_id[str(root_c)]["site_id"] == str(site_id)
    assert by_id[str(child_c)]["parent_id"] == str(root_c) and by_id[str(child_c)]["is_mount_root"] is False
    assert by_id[str(child_c)]["path_code"] == "GROUP/PLANT-A/L1"
    assert str(sibling_c) not in by_id
    assert preview["mount_root_ids"] == [str(root_c).lower()]

    with pytest.raises(AppError) as stale:
        await mnt.preview_mount(SimpleNamespace(), tenant_id=tenant_id, fleet_id=fleet_id, center_parent_id=parent, origin_root_id=root_c, expected_catalog_revision=6)  # type: ignore[arg-type]
    assert stale.value.status == 409 and stale.value.code == "EXPECTED_REVISION"


async def test_two_explicit_factory_roots_under_common_parent_keep_distinct_origins_and_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, parent, site_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    mounts_rows = [
        {"mount_id": uuid4(), "fleet_installation_id": uuid4(), "origin_installation_id": uuid4(), "origin_root_id": uuid4(), "center_parent_id": parent, "mount_alias": None, "edge_label": "Node Alpha", "link_status": "ONLINE", "last_seen_at": now, "center_parent_exists": parent, "center_parent_site_id": site_id, "center_parent_path_code": "GROUP", "center_parent_name": "Operations"},
        {"mount_id": uuid4(), "fleet_installation_id": uuid4(), "origin_installation_id": uuid4(), "origin_root_id": uuid4(), "center_parent_id": parent, "mount_alias": None, "edge_label": "Node Beta", "link_status": "ONLINE", "last_seen_at": now, "center_parent_exists": parent, "center_parent_site_id": site_id, "center_parent_path_code": "GROUP", "center_parent_name": "Operations"},
    ]
    shared_origin_resource = uuid4()
    f1_c, f2_c, k1_c, k2_c, other1_c, other2_c = (uuid4() for _ in range(6))
    type_id = uuid4()
    all_rows: list[dict[str, Any]] = []
    for mount, fleet_code, factory_c, factory_code, device_c, other_c in (
        (mounts_rows[0], "A", f1_c, "PLANT-A", k1_c, other1_c),
        (mounts_rows[1], "B", f2_c, "PLANT-B", k2_c, other2_c),
    ):
        oiid = mount["origin_installation_id"]
        factory_o = mount["origin_root_id"]
        mount["origin_root_id"] = str(factory_o).upper()
        all_rows.extend([
            {"center_id": factory_c, "origin_id": factory_o, "mapped_parent_id": uuid4(), "mapped_type_id": type_id, "type_key": "plant", "code": factory_code, "name": f"Plant {fleet_code}", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": oiid, "fleet_installation_id": mount["fleet_installation_id"], "edge_label": mount["edge_label"], "link_status": "ONLINE", "last_seen_at": now},
            {"center_id": device_c, "origin_id": shared_origin_resource, "mapped_parent_id": factory_c, "mapped_type_id": type_id, "type_key": "machine", "code": "EQ-7", "name": "EQ-7", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": oiid, "fleet_installation_id": mount["fleet_installation_id"], "edge_label": mount["edge_label"], "link_status": "ONLINE", "last_seen_at": now},
            {"center_id": other_c, "origin_id": uuid4(), "mapped_parent_id": None, "mapped_type_id": type_id, "type_key": "plant", "code": "OTHER", "name": "Outside root", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": oiid, "fleet_installation_id": mount["fleet_installation_id"], "edge_label": mount["edge_label"], "link_status": "ONLINE", "last_seen_at": now},
        ])

    async def fake_fetch_all(_s: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM edge_mounts em" in sql:
            return mounts_rows
        if "FROM replica_resources rr" in sql:
            return all_rows
        if "FROM replica_types" in sql:
            return [{"center_id": type_id, "origin_id": uuid4(), "origin_installation_id": mounts_rows[0]["origin_installation_id"], "key": "plant", "name": "Plant", "category": "ASSET"}]
        return []

    monkeypatch.setattr(mnt, "fetch_all", fake_fetch_all)
    rows = await mnt.load_mounted_resource_rows(SimpleNamespace(), tenant_id)  # type: ignore[arg-type]
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {str(f1_c), str(k1_c), str(f2_c), str(k2_c)}
    assert by_id[str(k1_c)]["origin_id"] == by_id[str(k2_c)]["origin_id"] == str(shared_origin_resource)
    assert str(k1_c) != str(k2_c)
    assert by_id[str(f1_c)]["parent_id"] == str(parent) and by_id[str(f2_c)]["parent_id"] == str(parent)
    assert by_id[str(k1_c)]["parent_id"] == str(f1_c) and by_id[str(k2_c)]["parent_id"] == str(f2_c)
    assert by_id[str(k1_c)]["path_code"] == "GROUP/PLANT-A/EQ-7"
    assert by_id[str(k2_c)]["path_code"] == "GROUP/PLANT-B/EQ-7"
    assert by_id[str(k1_c)]["site_id"] == by_id[str(k2_c)]["site_id"] == str(site_id)
    assert by_id[str(f1_c)]["is_mount_root"] is True and by_id[str(f2_c)]["is_mount_root"] is True
    assert by_id[str(k1_c)]["is_mount_root"] is False and by_id[str(k2_c)]["is_mount_root"] is False
    assert len(all_rows) == 6  # every original Edge resource remains in the origin catalog


async def test_list_mounts_reports_catalog_version_and_root_scope_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    now = datetime.now(timezone.utc)
    base = {
        "fleet_installation_id": uuid4(),
        "origin_installation_id": uuid4(),
        "edge_label": "Node Alpha",
        "link_status": "ONLINE",
        "last_seen_at": now,
        "enrollment_state": "CONFIRMED",
        "center_parent_id": uuid4(),
        "center_parent_name": "Operations",
        "center_parent_exists": uuid4(),
        "alias": None,
        "status": "ACTIVE",
        "catalog_revision": 5,
        "scope_revision": 2,
        "version": 3,
        "updated_at": now,
    }
    rows = [
        {**base, "id": uuid4(), "origin_root_id": uuid4(), "origin_root_center_id": uuid4(), "origin_root_name": "Plant Alpha"},
        {**base, "id": uuid4(), "origin_root_id": uuid4(), "origin_root_center_id": None, "origin_root_name": None},
    ]

    async def fake_fetch_all(_s: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        assert "replica_catalog_state rcs" in sql and "fi.enrollment_state" in sql
        return rows

    monkeypatch.setattr(mnt, "fetch_all", fake_fetch_all)
    mounts = await mnt.list_mounts(SimpleNamespace(), tenant_id=tenant_id)  # type: ignore[arg-type]
    assert mounts[0]["status"] == "ACTIVE" and mounts[0]["origin_root_center_id"] == str(rows[0]["origin_root_center_id"])
    assert mounts[0]["catalog_revision"] == 5 and mounts[0]["scope_revision"] == 2
    assert mounts[1]["status"] == "SCOPE_CONFLICT" and mounts[1]["catalog_revision"] == 5


def test_scope_deny_beats_selected_descendants_even_without_relation_rows():
    from factorix.application.replication.catalog_export import _allowed_resource_set, _requires_snapshot

    resources = [{"id": "root"}, {"id": "plant", "parent_id": "root"}, {"id": "asset", "parent_id": "plant"}]
    scope = {"mode": "SELECTED", "resource_ids": ["asset", "plant"], "denied_resource_ids": ["root"]}
    assert _allowed_resource_set(resources, [], scope) == set()
    assert _allowed_resource_set(resources, [], {**scope, "denied_resource_ids": []}) == {"plant", "asset"}
    assert _allowed_resource_set(resources, [], {"mode": "SELECTED"}) == set()
    assert _requires_snapshot(scope, [{"entity_kind": "resource"}])
    assert _requires_snapshot({"mode": "ALL", "denied_signal_ids": ["private"]}, [{"entity_kind": "signal"}])
    assert _requires_snapshot({"mode": "ALL"}, [{"entity_kind": "catalog_snapshot"}])
    assert not _requires_snapshot({"mode": "ALL"}, [{"entity_kind": "resource"}])


def test_center_installs_only_declared_sharing_metadata():
    from factorix.application.replication.catalog_import import _received_sharing

    scope = {"mode": "SELECTED", "resource_ids": ["asset"], "restricted": True}
    assert _received_sharing({"scope_revision": 2, "sharing": {**scope, "extra": "ignored"}}) == {
        **scope, "scope_revision": 2
    }
    with pytest.raises(AppError):
        _received_sharing({"scope_revision": 2, "sharing": {**scope, "restricted": False}})


@pytest.mark.asyncio
async def test_leader_reconciles_same_revision_once_after_ack_and_retries_with_backoff(monkeypatch):
    clock = [10.0]
    peer = {"id": uuid4(), "tenant_id": uuid4(), "last_pushed_catalog_rev": 1088, "sync_paused": True}
    session = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(ce, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ce, "get_profile", AsyncMock(return_value={"role": "EDGE"}))
    monkeypatch.setattr(ce, "fetch_one", AsyncMock(return_value=peer))
    monkeypatch.setattr(ce, "fetch_all", AsyncMock(return_value=[]))
    push = AsyncMock(side_effect=[TimeoutError(), {}, {}, {}])
    monkeypatch.setattr(ce, "push_catalog_snapshot_from_edge", push)
    worker = ce.EdgeCatalogWorker()
    assert await worker(session) == 0
    peer.update(sync_paused=False, security_suspended=True)
    assert await worker(session) == 0
    push.assert_not_awaited()
    peer["security_suspended"] = False
    with pytest.raises(TimeoutError):
        await worker(session)
    assert worker.active_peer is None
    assert await worker(session) == 0
    push.assert_awaited_once()
    clock[0] += 1
    assert await worker(session) == 1
    assert await worker(session) == 0
    assert push.await_count == 2
    peer["id"] = uuid4()
    assert await worker(session) == 1
    assert await ce.EdgeCatalogWorker()(session) == 1
    assert session.commit.await_count == 3


def test_binding_changes_need_the_derived_catalog_relations():
    for kind in ("signal", "connection"):
        assert ce._requires_snapshot({"mode": "ALL"}, [{"entity_kind": kind}])
