"""Center-side staging, immutable identity mapping, and atomic catalog projection activation."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.peer_lock import lock_fleet_for_replica_write, lock_replica_peer
from factorix.modules.common import as_uuid, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


def _parse_optional_ts(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


async def _sync_tx(session: AsyncSession, lock_key: int) -> None:
    if not _is_postgres(session):
        return
    await session.execute(text("SET LOCAL synchronous_commit = on"))
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


async def resolve_or_create_center_id(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID,
    origin_tenant_id: UUID,
    kind: str,
    origin_id: UUID,
    revision: int = 1,
) -> UUID:
    """Return immutable Center mapped UUID for `(tenant, origin_inst, origin_tenant, kind, origin_id)`."""
    existing = await fetch_one(
        session,
        """
        SELECT center_id FROM replica_identity_map
        WHERE tenant_id = :tid
          AND origin_installation_id = :oiid
          AND origin_tenant_id = :otid
          AND kind = :kind
          AND origin_id = :oid
        """,
        {"tid": tenant_id, "oiid": origin_installation_id, "otid": origin_tenant_id, "kind": kind, "oid": origin_id},
    )
    if existing is not None:
        return as_uuid(existing["center_id"])

    center_id = uuid4()
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO replica_identity_map (
            id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id, origin_revision, created_at, updated_at
        )
        VALUES (:id, :tid, :oiid, :otid, :kind, :oid, :cid, :rev, :now, :now)
        """,
        {
            "id": uuid4(),
            "tid": tenant_id,
            "oiid": origin_installation_id,
            "otid": origin_tenant_id,
            "kind": kind,
            "oid": origin_id,
            "cid": center_id,
            "rev": revision,
            "now": now,
        },
    )
    return center_id


_SIGNAL_BATCH_SIZE = 1000


async def _resolve_snapshot_signal_ids(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID,
    origin_tenant_id: UUID,
    signals: list[dict[str, Any]],
) -> dict[tuple[str, str], UUID]:
    scope = {"tid": tenant_id, "oiid": origin_installation_id, "otid": origin_tenant_id}
    mapped: dict[tuple[str, str], UUID] = {}
    for start in range(0, len(signals), _SIGNAL_BATCH_SIZE):
        batch = signals[start : start + _SIGNAL_BATCH_SIZE]
        revisions: dict[UUID, int] = {}
        for signal in batch:
            revisions.setdefault(
                UUID(str(signal["origin_id"])),
                int(signal.get("revision") or signal.get("version") or signal.get("published_revision") or 1),
            )
        params = {**scope, "oids": list(revisions)}
        await execute(
            session,
            """
            INSERT INTO replica_identity_map (
                id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id, origin_revision
            )
            SELECT gen_random_uuid(), :tid, :oiid, :otid, 'signal', origin_id, gen_random_uuid(), revision
            FROM unnest(CAST(:oids AS uuid[]), CAST(:revisions AS integer[])) AS batch(origin_id, revision)
            ON CONFLICT (tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id) DO NOTHING
            """,
            {**params, "revisions": list(revisions.values())},
        )
        # A separate statement sees the persisted IDs even if a concurrent writer won a conflict.
        rows = await fetch_all(
            session,
            """
            SELECT origin_id, center_id FROM replica_identity_map
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid
              AND kind = 'signal' AND origin_id = ANY(CAST(:oids AS uuid[]))
            """,
            params,
        )
        ids = {as_uuid(row["origin_id"]): as_uuid(row["center_id"]) for row in rows}
        for signal in batch:
            oid = str(signal["origin_id"])
            mapped[("signal", oid)] = ids[UUID(oid)]
    return mapped


_RETIRE_TABLES = {"resource": "replica_resources", "signal": "replica_signals", "model": "replica_models", "dashboard": "replica_dashboards"}


async def _assert_not_retired(session: AsyncSession, tenant_id: UUID, origin_inst: UUID, origin_tenant: UUID, identities: list[tuple[str, UUID]]) -> None:
    if not identities:
        return
    retired = await fetch_all(session, """SELECT m.origin_id FROM replica_identity_map m
        JOIN replica_catalog_changes c ON c.tenant_id=m.tenant_id AND c.entity_id=m.center_id AND c.entity_kind=m.kind
        WHERE m.tenant_id=:tid AND m.origin_installation_id=:oiid AND m.origin_tenant_id=:otid
          AND (m.kind,m.origin_id) IN (SELECT kind,id FROM unnest(CAST(:kinds AS text[]),CAST(:ids AS uuid[])) AS requested(kind,id)) AND c.operation='TOMBSTONE'
          AND c.payload_json->>'status'='DELETED'
          AND c.payload_json->>'origin_installation_id'=m.origin_installation_id::text
          AND c.payload_json->>'origin_tenant_id'=m.origin_tenant_id::text
          AND c.payload_json->>'origin_id'=m.origin_id::text LIMIT 1""",
        {"tid":tenant_id,"oiid":origin_inst,"otid":origin_tenant,"ids":[oid for _,oid in identities],"kinds":[kind for kind,_ in identities]})
    if retired:
        raise AppError(409,"RETIRED_IDENTITY","Catalog includes a permanently deleted identity.")


def _related_identities(kind: str, payload: dict[str, Any]) -> list[tuple[str, UUID]]:
    refs = []
    if kind == "resource":
        refs.append(("resource", payload.get("origin_parent_id")))
    elif kind in {"signal", "model"}:
        refs.append(("resource", payload.get("origin_resource_id") or payload.get("resource_id")))
    elif kind == "relation":
        refs.extend(((str(payload.get("from_kind") or "resource"), payload.get("from_origin_id")),
                     (str(payload.get("to_kind") or "resource"), payload.get("to_origin_id"))))
    return [(ref_kind, UUID(str(ref))) for ref_kind, ref in refs if ref]


async def _retire_projection(session: AsyncSession, *, tenant_id: UUID, origin_inst: UUID, origin_tenant: UUID, kind: str, origin_id: UUID, center_id: UUID, revision: int) -> None:
    from factorix.application.replication.catalog_export import record_catalog_change
    params = {"tid":tenant_id,"oiid":origin_inst,"cid":center_id}
    if kind == "resource":
        for table, column in (("replica_resources","mapped_parent_id"),("replica_signals","mapped_resource_id"),("replica_models","mapped_resource_id")):
            if await fetch_one(session,f"SELECT center_id FROM {table} WHERE tenant_id=:tid AND origin_installation_id=:oiid AND {column}=:cid LIMIT 1",params):
                raise AppError(409,"DEPENDENT_MIRRORS","Catalog must move dependent mirrors before deletion.")
    await record_catalog_change(session,tenant_id=tenant_id,entity_kind=kind,entity_id=center_id,operation="TOMBSTONE",payload={"status":"DELETED","origin_installation_id":str(origin_inst),"origin_tenant_id":str(origin_tenant),"origin_id":str(origin_id),"origin_revision":revision})
    await execute(session,"DELETE FROM replica_relations WHERE tenant_id=:tid AND origin_installation_id=:oiid AND (mapped_from_id=:cid OR mapped_to_id=:cid)",params)
    await execute(session,f"DELETE FROM {_RETIRE_TABLES[kind]} WHERE tenant_id=:tid AND origin_installation_id=:oiid AND center_id=:cid",params)


def _received_sharing(manifest: dict[str, Any]) -> dict[str, Any]:
    sharing = manifest.get("sharing")
    if isinstance(sharing, dict) and sharing.get("mode") in ("ALL", "SELECTED"):
        ids = sharing.get("resource_ids")
        revision = manifest.get("scope_revision")
        restricted = sharing.get("restricted")
        if isinstance(ids, list) and all(isinstance(value, str) for value in ids) and (
            type(revision) is int and revision > 0 and type(restricted) is bool
            and (restricted or sharing["mode"] == "ALL")
        ):
            return {"mode": sharing["mode"], "resource_ids": ids, "restricted": restricted,
                    "scope_revision": revision}
    raise AppError(409, "INVALID_CATALOG_SCOPE", "A valid sharing mode and revision are required.")


async def _activate_staged_snapshot(
    session: AsyncSession,
    *,
    peer: dict[str, Any] | None = None,
    tenant_id: UUID,
    origin_installation_id: UUID,
    origin_tenant_id: UUID,
    manifest: dict[str, Any],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    merged: dict[str, list[dict[str, Any]]] = {
        "resource_types": [],
        "resources": [],
        "relations": [],
        "connections": [],
        "signals": [],
        "models": [],
        "dashboards": [],
        "storage_inventory": [],
    }
    for ch in sorted(chunks, key=lambda c: int(c["chunk_index"])):
        p = ch.get("payload_json") or {}
        for k in merged:
            merged[k].extend(p.get(k) or [])

    await _assert_not_retired(session,tenant_id,origin_installation_id,origin_tenant_id,
        [(kind, UUID(str(item["origin_id"]))) for kind,key in (("resource","resources"),("signal","signals"),("model","models"),("dashboard","dashboards")) for item in merged[key]] + [ref for kind,key in (("resource","resources"),("signal","signals"),("model","models"),("relation","relations")) for item in merged[key] for ref in _related_identities(kind,item)])

    await lock_fleet_for_replica_write(
        session, tenant_id=tenant_id, origin_installation_id=origin_installation_id
    )
    # 1. Resolve immutable mapped IDs for every entity kind before writing projections
    postgres = _is_postgres(session)
    id_cache: dict[tuple[str, str], UUID] = {}
    kind_pairs = (
        ("resource_type", "resource_types"),
        ("resource", "resources"),
        ("relation", "relations"),
        ("connection", "connections"),
        ("signal", "signals"),
        ("model", "models"),
        ("dashboard", "dashboards"),
        ("storage", "storage_inventory"),
    )
    for map_kind, list_key in kind_pairs:
        if postgres and map_kind == "signal":
            id_cache.update(await _resolve_snapshot_signal_ids(
                session,
                tenant_id=tenant_id,
                origin_installation_id=origin_installation_id,
                origin_tenant_id=origin_tenant_id,
                signals=merged[list_key],
            ))
            continue
        for item in merged[list_key]:
            oid_str = str(item["origin_id"])
            id_cache[(map_kind, oid_str)] = await resolve_or_create_center_id(
                session,
                tenant_id=tenant_id,
                origin_installation_id=origin_installation_id,
                origin_tenant_id=origin_tenant_id,
                kind=map_kind,
                origin_id=UUID(oid_str),
                revision=int(item.get("revision") or item.get("version") or item.get("published_revision") or 1),
            )

    # 2. Replace active projection tables atomically for this origin_installation_id
    for tbl in (
        "replica_storage_inventory",
        "replica_dashboards",
        "replica_models",
        "replica_signals",
        "replica_connections",
        "replica_relations",
        "replica_resources",
        "replica_types",
    ):
        await execute(
            session,
            f"DELETE FROM {tbl} WHERE tenant_id = :tid AND origin_installation_id = :oiid",
            {"tid": tenant_id, "oiid": origin_installation_id},
        )

    now = utcnow()
    for rt in merged["resource_types"]:
        await execute(
            session,
            """
            INSERT INTO replica_types (center_id, tenant_id, origin_installation_id, origin_id, key, name, category, schema_json, revision)
            VALUES (:cid, :tid, :oiid, :oid, :key, :name, :cat, CAST(:schema AS jsonb), :rev)
            """,
            {
                "cid": id_cache[("resource_type", str(rt["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(rt["origin_id"])),
                "key": str(rt["key"]),
                "name": str(rt["name"]),
                "cat": str(rt["category"]),
                "schema": canonical_json(rt.get("schema") or {}),
                "rev": int(rt.get("revision") or 1),
            },
        )

    for res in merged["resources"]:
        oid = str(res["origin_id"])
        parent_oid = res.get("origin_parent_id")
        type_oid = res.get("origin_type_id")
        await execute(
            session,
            """
            INSERT INTO replica_resources (
                center_id, tenant_id, origin_installation_id, origin_id, mapped_parent_id, mapped_type_id,
                type_key, code, name, description, status, revision, accessible, updated_at
            )
            VALUES (:cid, :tid, :oiid, :oid, :mpid, :mtid, :tkey, :code, :name, :desc, :st, :rev, TRUE, :now)
            """,
            {
                "cid": id_cache[("resource", oid)],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(oid),
                "mpid": id_cache.get(("resource", str(parent_oid))) if parent_oid else None,
                "mtid": id_cache.get(("resource_type", str(type_oid))) if type_oid else None,
                "tkey": str(res["type_key"]),
                "code": str(res["code"]),
                "name": str(res["name"]),
                "desc": str(res.get("description") or ""),
                "st": str(res.get("status") or "ACTIVE"),
                "rev": int(res.get("revision") or 1),
                "now": now,
            },
        )

    for rel in merged["relations"]:
        from_kind = str(rel.get("from_kind") or "resource")
        to_kind = str(rel.get("to_kind") or "resource")
        f_cid = id_cache.get((from_kind, str(rel["from_origin_id"])))
        t_cid = id_cache.get((to_kind, str(rel["to_origin_id"])))
        if f_cid is None or t_cid is None:
            continue  # drop cross-scope / unavailable-endpoint relation safely
        await execute(
            session,
            """
            INSERT INTO replica_relations (
                center_id, tenant_id, origin_installation_id, origin_id, mapped_from_id, mapped_to_id,
                relation_code, valid_from, valid_to
            )
            VALUES (:cid, :tid, :oiid, :oid, :fcid, :tcid, :code, :vfrom, :vto)
            """,
            {
                "cid": id_cache[("relation", str(rel["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(rel["origin_id"])),
                "fcid": f_cid,
                "tcid": t_cid,
                "code": str(rel["relation_code"]),
                "vfrom": _parse_optional_ts(rel.get("valid_from")),
                "vto": _parse_optional_ts(rel.get("valid_to")),
            },
        )

    for conn in merged["connections"]:
        await execute(
            session,
            """
            INSERT INTO replica_connections (
                center_id, tenant_id, origin_installation_id, origin_id, name, protocol, status, health,
                last_success_at, version, accessible
            )
            VALUES (:cid, :tid, :oiid, :oid, :name, :proto, :st, :health, :last_success_at, :ver, TRUE)
            """,
            {
                "cid": id_cache[("connection", str(conn["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(conn["origin_id"])),
                "name": str(conn["name"]),
                "proto": str(conn["protocol"]),
                "st": str(conn["status"]),
                "health": str(conn.get("health") or "UNKNOWN"),
                "last_success_at": _parse_optional_ts(conn.get("last_success_at")),
                "ver": int(conn.get("version") or 1),
            },
        )

    signal_insert = """
        INSERT INTO replica_signals (
            center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
            key, display_name, data_type, unit, expected_interval_ms, status, version, history_capable, accessible, updated_at
        )
        VALUES (:cid, :tid, :oiid, :oid, :rcid, :key, :dname, :dtype, :unit, :iv, :st, :ver, :hcap, TRUE, :now)
    """
    signal_statement = text(signal_insert)
    signal_rows: list[dict[str, Any]] = []
    for sig in merged["signals"]:
        res_cid = id_cache.get(("resource", str(sig["origin_resource_id"])))
        if res_cid is None:
            continue
        row = {
            "cid": id_cache[("signal", str(sig["origin_id"]))],
            "tid": tenant_id,
            "oiid": origin_installation_id,
            "oid": UUID(str(sig["origin_id"])),
            "rcid": res_cid,
            "key": str(sig["key"]),
            "dname": str(sig["display_name"]),
            "dtype": str(sig["data_type"]),
            "unit": sig.get("unit"),
            "iv": sig.get("expected_interval_ms"),
            "st": str(sig.get("status") or "ACTIVE"),
            "ver": int(sig.get("version") or 1),
            "hcap": bool(sig.get("history_capable", True)),
            "now": now,
        }
        if not postgres:
            await execute(session, signal_insert, row)
            continue
        signal_rows.append(row)
        if len(signal_rows) == _SIGNAL_BATCH_SIZE:
            await session.execute(signal_statement, signal_rows)
            signal_rows = []
    if signal_rows:
        await session.execute(signal_statement, signal_rows)

    for mod in merged["models"]:
        res_oid = mod.get("origin_resource_id")
        await execute(
            session,
            """
            INSERT INTO replica_models (
                center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                name, status, schema_version, fields_json, safe_spec_json, revision, accessible, updated_at
            )
            VALUES (:cid, :tid, :oiid, :oid, :rcid, :name, :st, :sver, CAST(:fields AS jsonb), CAST(:spec AS jsonb), :rev, TRUE, :now)
            """,
            {
                "cid": id_cache[("model", str(mod["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(mod["origin_id"])),
                "rcid": id_cache.get(("resource", str(res_oid))) if res_oid else None,
                "name": str(mod["name"]),
                "st": str(mod.get("status") or "ACTIVE"),
                "sver": int(mod.get("schema_version") or 1),
                "fields": canonical_json(mod.get("fields") or []),
                "spec": canonical_json(mod.get("safe_spec") or {}),
                "rev": int(mod.get("revision") or 1),
                "now": now,
            },
        )

    for dash in merged["dashboards"]:
        await execute(
            session,
            """
            INSERT INTO replica_dashboards (
                center_id, tenant_id, origin_installation_id, origin_id,
                name, description, published_revision, document_json, assets_manifest_json, accessible, updated_at
            )
            VALUES (:cid, :tid, :oiid, :oid, :name, :desc, :rev, CAST(:doc AS jsonb), CAST(:assets AS jsonb), TRUE, :now)
            """,
            {
                "cid": id_cache[("dashboard", str(dash["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(dash["origin_id"])),
                "name": str(dash["name"]),
                "desc": str(dash.get("description") or ""),
                "rev": int(dash.get("published_revision") or 1),
                "doc": canonical_json(dash.get("document") or {}),
                "assets": canonical_json(dash.get("assets_manifest") or []),
                "now": now,
            },
        )

    for st in merged["storage_inventory"]:
        await execute(
            session,
            """
            INSERT INTO replica_storage_inventory (
                center_id, tenant_id, origin_installation_id, origin_id,
                kind, logical_name, schema_json, retention_days, size_bytes, recorded_sources_count, sampled_at, accessible
            )
            VALUES (:cid, :tid, :oiid, :oid, :kind, :lname, CAST(:schema AS jsonb), :ret, :sz, :cnt, :now, TRUE)
            """,
            {
                "cid": id_cache[("storage", str(st["origin_id"]))],
                "tid": tenant_id,
                "oiid": origin_installation_id,
                "oid": UUID(str(st["origin_id"])),
                "kind": str(st["kind"]),
                "lname": str(st["logical_name"]),
                "schema": canonical_json(st.get("schema") or {}),
                "ret": st.get("retention_days"),
                "sz": st.get("size_bytes"),
                "cnt": int(st.get("recorded_sources_count") or 0),
                "now": now,
            },
        )

    # Scope is activated with the projection. Never copy local denial lists into
    # the peer manifest. Missing identities are inaccessible by construction.
    if "sharing" in manifest:
        sharing = _received_sharing(manifest)
        await execute(
            session,
            """UPDATE peer_trust SET export_scope_json=CAST(:scope AS jsonb), updated_at=:now
               WHERE tenant_id=:tid AND peer_installation_id=:oiid AND peer_tenant_id=:otid
                 AND direction='CENTER_TO_EDGE' AND peer_role='EDGE'
                 AND state IN ('ACTIVE','ROTATING') AND revoked_at IS NULL""",
            {"scope": canonical_json(sharing), "now": now, "tid": tenant_id,
             "oiid": origin_installation_id, "otid": origin_tenant_id},
        )

    cat_rev = int(manifest["catalog_revision"])
    await execute(
        session,
        """
        INSERT INTO replica_catalog_state (
            tenant_id, origin_installation_id, origin_tenant_id, scope_revision, applied_revision,
            high_water_seq, manifest_checksum, last_snapshot_id, last_applied_at, created_at, updated_at
        )
        VALUES (:tid, :oiid, :otid, :srev, :crev, :hw, :csum, :sid, :now, :now, :now)
        ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
            scope_revision = EXCLUDED.scope_revision,
            applied_revision = EXCLUDED.applied_revision,
            high_water_seq = EXCLUDED.high_water_seq,
            manifest_checksum = EXCLUDED.manifest_checksum,
            last_snapshot_id = EXCLUDED.last_snapshot_id,
            last_applied_at = EXCLUDED.last_applied_at,
            updated_at = EXCLUDED.updated_at
        """,
        {
            "tid": tenant_id,
            "oiid": origin_installation_id,
            "otid": origin_tenant_id,
            "srev": int(manifest.get("scope_revision") or 1),
            "crev": cat_rev,
            "hw": int(manifest.get("high_water_seq") or 0),
            "csum": str(manifest.get("content_hash") or ""),
            "sid": UUID(str(manifest["snapshot_id"])),
            "now": now,
        },
    )
    await execute(
        session,
        """
        UPDATE fleet_installations
        SET last_successful_sync_at = :now, sync_state = 'UP_TO_DATE', updated_at = :now
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND desired_paused = FALSE
        """,
        {"now": now, "tid": tenant_id, "oiid": origin_installation_id},
    )
    await execute(
        session,
        "DELETE FROM replica_catalog_staging WHERE tenant_id = :tid AND origin_installation_id = :oiid AND snapshot_id = :sid",
        {"tid": tenant_id, "oiid": origin_installation_id, "sid": UUID(str(manifest["snapshot_id"]))},
    )
    if postgres and peer is not None:
        from .external_export import install_export_snapshot

        await install_export_snapshot(session, peer=peer, tenant=tenant_id, origin=origin_installation_id,
                                      otid=origin_tenant_id, revision=cat_rev,
                                      scope_revision=int(manifest.get("scope_revision") or 1),
                                      signals=merged["signals"], assets=merged["resources"], models=merged["models"])
    return {"status": "APPLIED", "applied_revision": cat_rev, "counts": manifest.get("counts_by_kind") or {}}


async def ingest_catalog_snapshot_chunk(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Stage bounded catalog snapshot chunk and atomically activate once all chunks match."""
    manifest = body.get("manifest") or {}
    chunk_idx = int(body.get("chunk_index", 0))
    chunk_count = int(manifest.get("chunk_count", 1))
    if not 0 <= chunk_idx < chunk_count:
        raise AppError(409, "CHUNK_INDEX_OUT_OF_RANGE", "Snapshot chunk index is outside the declared range.")
    snapshot_id = UUID(str(manifest["snapshot_id"]))
    payload = body.get("payload") or {}
    presented_hash = str(body.get("chunk_hash") or "").lower()
    computed_hash = canonical_hash(payload)
    if not hmac.compare_digest(computed_hash, presented_hash):
        raise AppError(409, "CHUNK_HASH_MISMATCH", "Snapshot chunk hash mismatch.")

    tenant_id = peer["tenant_id"]
    origin_inst_id = peer["origin_installation_id"]
    origin_tenant_id = peer["origin_tenant_id"]

    # Snapshot and delta activation share the transaction lock. A delayed snapshot must
    # never replace a projection after the origin has applied a newer revision.
    if (str(manifest.get("origin_installation_id") or origin_inst_id) != str(origin_inst_id) or
        str(manifest.get("origin_tenant_id") or origin_tenant_id) != str(origin_tenant_id)):
        raise AppError(409,"ORIGIN_MISMATCH","Snapshot origin does not match the enrolled Edge.")
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=origin_inst_id)
    await _sync_tx(session, lock_key=74200302)
    state = await fetch_one(session, """SELECT applied_revision, scope_revision FROM replica_catalog_state
        WHERE tenant_id=:tid AND origin_installation_id=:oiid""", {"tid":tenant_id,"oiid":origin_inst_id})
    if state is not None and int(manifest["catalog_revision"]) < int(state["applied_revision"]):
        raise AppError(409, "STALE_CATALOG", "Snapshot is older than the applied catalog revision.")
    if state is not None and int(manifest.get("scope_revision") or 1) < int(state.get("scope_revision") or 1):
        raise AppError(409, "STALE_SCOPE", "Snapshot is older than the applied export scope.")
    existing = await fetch_one(
        session,
        """
        SELECT chunk_hash FROM replica_catalog_staging
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND snapshot_id = :sid AND chunk_index = :cidx
        """,
        {"tid": tenant_id, "oiid": origin_inst_id, "sid": snapshot_id, "cidx": chunk_idx},
    )
    if existing is not None:
        if not hmac.compare_digest(str(existing["chunk_hash"]), computed_hash):
            raise AppError(409, "CHUNK_HASH_MISMATCH", "Chunk index already staged with different content hash.")
    else:
        await execute(
            session,
            """
            INSERT INTO replica_catalog_staging (
                tenant_id, origin_installation_id, snapshot_id, chunk_index, chunk_count,
                chunk_hash, manifest_json, payload_json, expires_at, created_at
            )
            VALUES (
                :tid, :oiid, :sid, :cidx, :ccount,
                :chash, CAST(:manifest AS jsonb), CAST(:payload AS jsonb), :exp, :now
            )
            """,
            {
                "tid": tenant_id,
                "oiid": origin_inst_id,
                "sid": snapshot_id,
                "cidx": chunk_idx,
                "ccount": chunk_count,
                "chash": computed_hash,
                "manifest": canonical_json(manifest),
                "payload": canonical_json(payload),
                "exp": utcnow() + timedelta(hours=1),
                "now": utcnow(),
            },
        )

    scope = {"tid": tenant_id, "oiid": origin_inst_id, "sid": snapshot_id}
    completeness = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS staged_chunks,
               COUNT(CASE WHEN chunk_count = :ccount AND chunk_index < :ccount THEN 1 END) AS matching_chunks
        FROM replica_catalog_staging
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND snapshot_id = :sid
        """,
        {**scope, "ccount": chunk_count},
    )
    assert completeness is not None  # Aggregate SELECT always returns a row.
    staged_count = completeness["staged_chunks"]
    if completeness["matching_chunks"] != staged_count:
        raise AppError(409, "CHUNK_COUNT_MISMATCH", "Snapshot chunks disagree on the declared chunk count.")
    if staged_count < chunk_count:
        return {"status": "STAGED", "staged_chunks": staged_count, "chunk_count": chunk_count}

    staged = await fetch_all(
        session,
        """
        SELECT chunk_index, manifest_json, payload_json FROM replica_catalog_staging
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND snapshot_id = :sid
        ORDER BY chunk_index ASC
        """,
        scope,
    )

    if [int(row["chunk_index"]) for row in staged] != list(range(chunk_count)) or any(
        canonical_hash(row["manifest_json"]) != canonical_hash(manifest) for row in staged
    ):
        raise AppError(409,"MANIFEST_MISMATCH","Snapshot chunks disagree on the declared manifest.")

    return await _activate_staged_snapshot(
        session, peer=peer,
        tenant_id=tenant_id,
        origin_installation_id=origin_inst_id,
        origin_tenant_id=origin_tenant_id,
        manifest=manifest,
        chunks=staged,
    )


async def ingest_catalog_deltas(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Apply ordered incremental catalog deltas (`from_revision == applied_revision + 1`)."""
    tenant_id = peer["tenant_id"]
    origin_inst_id = peer["origin_installation_id"]
    origin_tenant_id = peer["origin_tenant_id"]
    from_rev = int(body.get("from_revision") or 0)
    to_rev = int(body.get("to_revision") or from_rev)
    changes = list(body.get("changes") or [])

    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=origin_inst_id)
    await _sync_tx(session, lock_key=74200302)
    state = await fetch_one(
        session,
        """SELECT applied_revision, scope_revision,
                  EXISTS (SELECT 1 FROM peer_trust pt WHERE pt.tenant_id=:tid
                      AND pt.peer_installation_id=:oiid AND pt.direction='CENTER_TO_EDGE'
                      AND pt.state IN ('ACTIVE','ROTATING') AND pt.revoked_at IS NULL
                      AND pt.export_scope_json->>'restricted'='true') AS restricted
            FROM replica_catalog_state WHERE tenant_id = :tid AND origin_installation_id = :oiid""",
        {"tid": tenant_id, "oiid": origin_inst_id},
    )
    if state is None:
        raise AppError(409, "CATALOG_SNAPSHOT_REQUIRED", "Apply a complete catalog before sending changes.")
    applied = int(state["applied_revision"])
    if to_rev <= applied:
        return {"status": "DUPLICATE_APPLIED", "applied_revision": applied}
    if state.get("restricted") or int(body.get("scope_revision") or 1) != int(state.get("scope_revision") or 1):
        raise AppError(409, "CATALOG_SNAPSHOT_REQUIRED", "Sharing changes require a complete scoped catalog.")
    if from_rev != applied + 1:
        raise AppError(
            409,
            "EXPECTED_REVISION",
            f"Catalog delta out of order: expected revision {applied + 1}, got {from_rev}.",
            extra={"expected_revision": applied + 1, "applied_revision": applied},
        )

    ordered = sorted(changes, key=lambda x: int(x.get("revision") or 0))
    revisions = sorted({int(ch.get("revision") or 0) for ch in ordered})
    keys = {(int(ch.get("revision") or 0), str(ch["entity_kind"]), str(ch["entity_id"])) for ch in ordered}
    if len(keys) != len(ordered) or len(revisions) != to_rev - from_rev + 1 or any(rev != from_rev + i for i, rev in enumerate(revisions)):
        raise AppError(409, "EXPECTED_REVISION", "Catalog changes do not cover the declared revision interval.")
    await _assert_not_retired(session,tenant_id,origin_inst_id,origin_tenant_id,
        [(str(ch["entity_kind"]),UUID(str(ch["entity_id"]))) for ch in ordered if str(ch["operation"]).upper()=="UPSERT"] + [ref for ch in ordered if str(ch["operation"]).upper()=="UPSERT" for ref in _related_identities(str(ch["entity_kind"]),ch.get("payload") or {})])
    now = utcnow()
    retired_in_batch = set()
    for ch in ordered:
        kind = str(ch["entity_kind"])
        origin_id = UUID(str(ch["entity_id"]))
        op = str(ch["operation"]).upper()
        payload = dict(ch.get("payload") or {})
        identity = (kind,origin_id)
        if op=="UPSERT" and (identity in retired_in_batch or any(ref in retired_in_batch for ref in _related_identities(kind,payload))):
            raise AppError(409,"RETIRED_IDENTITY","A later change reuses a deleted identity.")
        if op=="TOMBSTONE" and payload.get("status")=="DELETED":
            retired_in_batch.add(identity)
        cid = await resolve_or_create_center_id(
            session,
            tenant_id=tenant_id,
            origin_installation_id=origin_inst_id,
            origin_tenant_id=origin_tenant_id,
            kind=kind,
            origin_id=origin_id,
            revision=int(ch.get("revision") or to_rev),
        )
        if op=="TOMBSTONE" and payload.get("status")=="DELETED" and kind in _RETIRE_TABLES:
            await _retire_projection(session,tenant_id=tenant_id,origin_inst=origin_inst_id,origin_tenant=origin_tenant_id,kind=kind,origin_id=origin_id,center_id=cid,revision=int(ch["revision"]))
            continue
        if kind == "resource":
            if op == "TOMBSTONE":
                await execute(
                    session,
                    "UPDATE replica_resources SET status = 'ARCHIVED', accessible = FALSE, updated_at = :now WHERE center_id = :cid AND tenant_id = :tid",
                    {"cid": cid, "tid": tenant_id, "now": now},
                )
                await execute(
                    session,
                    "UPDATE replica_signals SET accessible = FALSE, updated_at = :now WHERE tenant_id = :tid AND mapped_resource_id = :cid",
                    {"tid": tenant_id, "cid": cid, "now": now},
                )
            else:
                parent_oid = payload.get("origin_parent_id")
                parent_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind="resource",
                        origin_id=UUID(str(parent_oid)),
                    )
                    if parent_oid
                    else None
                )
                type_oid = payload.get("origin_type_id")
                type_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind="resource_type",
                        origin_id=UUID(str(type_oid)),
                    )
                    if type_oid
                    else None
                )
                await execute(
                    session,
                    """
                    INSERT INTO replica_resources (
                        center_id, tenant_id, origin_installation_id, origin_id, mapped_parent_id, mapped_type_id,
                        type_key, code, name, description, status, revision, accessible, updated_at
                    )
                    VALUES (:cid, :tid, :oiid, :oid, :mpid, :mtid, :tkey, :code, :name, :desc, :st, :rev, TRUE, :now)
                    ON CONFLICT (center_id) DO UPDATE SET
                        mapped_parent_id = EXCLUDED.mapped_parent_id,
                        mapped_type_id = COALESCE(EXCLUDED.mapped_type_id, replica_resources.mapped_type_id),
                        type_key = EXCLUDED.type_key,
                        code = EXCLUDED.code,
                        name = EXCLUDED.name,
                        description = EXCLUDED.description,
                        status = EXCLUDED.status,
                        revision = EXCLUDED.revision,
                        accessible = TRUE,
                        updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "cid": cid,
                        "tid": tenant_id,
                        "oiid": origin_inst_id,
                        "oid": origin_id,
                        "mpid": parent_cid,
                        "mtid": type_cid,
                        "tkey": str(payload.get("type_key") or "ASSET"),
                        "code": str(payload.get("code") or str(origin_id)[:8]),
                        "name": str(payload.get("name") or "Resource"),
                        "desc": str(payload.get("description") or ""),
                        "st": str(payload.get("status") or "ACTIVE"),
                        "rev": int(ch.get("revision") or to_rev),
                        "now": now,
                    },
                )
        elif kind == "signal":
            if op == "TOMBSTONE":
                await execute(
                    session,
                    "UPDATE replica_signals SET status = 'ARCHIVED', accessible = FALSE, updated_at = :now WHERE center_id = :cid AND tenant_id = :tid",
                    {"cid": cid, "tid": tenant_id, "now": now},
                )
            else:
                res_oid = payload.get("origin_resource_id") or payload.get("resource_id")
                res_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind="resource",
                        origin_id=UUID(str(res_oid)),
                    )
                    if res_oid
                    else None
                )
                await execute(
                    session,
                    """
                    INSERT INTO replica_signals (
                        center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                        key, display_name, data_type, unit, expected_interval_ms, status, version, history_capable, accessible, updated_at
                    )
                    VALUES (:cid, :tid, :oiid, :oid, :rcid, :key, :dname, :dtype, :unit, :iv, :st, :ver, :hcap, TRUE, :now)
                    ON CONFLICT (center_id) DO UPDATE SET
                        mapped_resource_id = COALESCE(EXCLUDED.mapped_resource_id, replica_signals.mapped_resource_id),
                        key = EXCLUDED.key,
                        display_name = EXCLUDED.display_name,
                        data_type = EXCLUDED.data_type,
                        unit = EXCLUDED.unit,
                        expected_interval_ms = EXCLUDED.expected_interval_ms,
                        status = EXCLUDED.status,
                        version = EXCLUDED.version,
                        history_capable = EXCLUDED.history_capable,
                        accessible = TRUE,
                        updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "cid": cid,
                        "tid": tenant_id,
                        "oiid": origin_inst_id,
                        "oid": origin_id,
                        "rcid": res_cid,
                        "key": str(payload.get("key") or str(origin_id)),
                        "dname": str(payload.get("display_name") or payload.get("key") or str(origin_id)),
                        "dtype": str(payload.get("data_type") or "float64"),
                        "unit": payload.get("unit"),
                        "iv": payload.get("expected_interval_ms"),
                        "st": str(payload.get("status") or "ACTIVE"),
                        "ver": int(payload.get("version") or 1),
                        "hcap": bool(payload.get("history_capable", True)),
                        "now": now,
                    },
                )
        elif kind == "connection":
            if op == "TOMBSTONE":
                await execute(
                    session,
                    "UPDATE replica_connections SET status = 'ARCHIVED', accessible = FALSE, updated_at = :now WHERE center_id = :cid AND tenant_id = :tid",
                    {"cid": cid, "tid": tenant_id, "now": now},
                )
            else:
                await execute(
                    session,
                    """
                    INSERT INTO replica_connections (
                        center_id, tenant_id, origin_installation_id, origin_id, name, protocol, status, health,
                        last_success_at, version, accessible, updated_at
                    )
                    VALUES (:cid, :tid, :oiid, :oid, :name, :proto, :st, :health, :last_success_at, :ver, TRUE, :now)
                    ON CONFLICT (center_id) DO UPDATE SET
                        name = EXCLUDED.name, protocol = EXCLUDED.protocol, status = EXCLUDED.status,
                        health = EXCLUDED.health, last_success_at = EXCLUDED.last_success_at,
                        version = EXCLUDED.version, accessible = TRUE, updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "cid": cid,
                        "tid": tenant_id,
                        "oiid": origin_inst_id,
                        "oid": origin_id,
                        "name": str(payload.get("name") or "Connection"),
                        "proto": str(payload.get("protocol") or "MODBUS_TCP"),
                        "st": str(payload.get("status") or "ACTIVE"),
                        "health": str(payload.get("health") or "HEALTHY"),
                        "last_success_at": _parse_optional_ts(payload.get("last_success_at")),
                        "ver": int(payload.get("version") or 1),
                        "now": now,
                    },
                )
        elif kind == "relation":
            if op == "TOMBSTONE":
                await execute(
                    session,
                    "UPDATE replica_relations SET valid_to = :now WHERE center_id = :cid AND tenant_id = :tid",
                    {"cid": cid, "tid": tenant_id, "now": now},
                )
            else:
                from_kind = str(payload.get("from_kind") or "resource")
                to_kind = str(payload.get("to_kind") or "resource")
                f_oid = payload.get("from_origin_id")
                t_oid = payload.get("to_origin_id")
                f_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind=from_kind,
                        origin_id=UUID(str(f_oid)),
                    )
                    if f_oid
                    else None
                )
                t_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind=to_kind,
                        origin_id=UUID(str(t_oid)),
                    )
                    if t_oid
                    else None
                )
                if f_cid is not None and t_cid is not None and payload.get("relation_code"):
                    await execute(
                        session,
                        """
                        INSERT INTO replica_relations (
                            center_id, tenant_id, origin_installation_id, origin_id, mapped_from_id,
                            mapped_to_id, relation_code, valid_from, valid_to
                        )
                        VALUES (:cid, :tid, :oiid, :oid, :fcid, :tcid, :code, :vfrom, :vto)
                        ON CONFLICT (center_id) DO UPDATE SET
                            mapped_from_id = EXCLUDED.mapped_from_id,
                            mapped_to_id = EXCLUDED.mapped_to_id,
                            relation_code = EXCLUDED.relation_code,
                            valid_from = EXCLUDED.valid_from,
                            valid_to = EXCLUDED.valid_to
                        """,
                        {
                            "cid": cid,
                            "tid": tenant_id,
                            "oiid": origin_inst_id,
                            "oid": origin_id,
                            "fcid": f_cid,
                            "tcid": t_cid,
                            "code": str(payload.get("relation_code")),
                            "vfrom": _parse_optional_ts(payload.get("valid_from")),
                            "vto": _parse_optional_ts(payload.get("valid_to")),
                        },
                    )
        elif kind == "model":
            if op == "TOMBSTONE":
                await execute(
                    session,
                    "UPDATE replica_models SET status = 'ARCHIVED', accessible = FALSE, updated_at = :now WHERE center_id = :cid AND tenant_id = :tid",
                    {"cid": cid, "tid": tenant_id, "now": now},
                )
            else:
                res_oid = payload.get("origin_resource_id") or payload.get("resource_id")
                res_cid = (
                    await resolve_or_create_center_id(
                        session,
                        tenant_id=tenant_id,
                        origin_installation_id=origin_inst_id,
                        origin_tenant_id=origin_tenant_id,
                        kind="resource",
                        origin_id=UUID(str(res_oid)),
                    )
                    if res_oid
                    else None
                )
                await execute(
                    session,
                    """
                    INSERT INTO replica_models (
                        center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                        name, status, schema_version, fields_json, safe_spec_json, revision, accessible, updated_at
                    )
                    VALUES (:cid, :tid, :oiid, :oid, :rcid, :name, :st, :sver, CAST(:fields AS jsonb), CAST(:spec AS jsonb), :rev, TRUE, :now)
                    ON CONFLICT (center_id) DO UPDATE SET
                        mapped_resource_id = COALESCE(EXCLUDED.mapped_resource_id, replica_models.mapped_resource_id),
                        name = EXCLUDED.name, status = EXCLUDED.status, schema_version = EXCLUDED.schema_version,
                        fields_json = EXCLUDED.fields_json, safe_spec_json = EXCLUDED.safe_spec_json,
                        revision = EXCLUDED.revision, accessible = TRUE, updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "cid": cid,
                        "tid": tenant_id,
                        "oiid": origin_inst_id,
                        "oid": origin_id,
                        "rcid": res_cid,
                        "name": str(payload.get("name") or "Model"),
                        "st": str(payload.get("status") or "RUNNING"),
                        "sver": int(payload.get("schema_version") or 1),
                        "fields": canonical_json(payload.get("fields") or []),
                        "spec": canonical_json(payload.get("safe_spec") or {}),
                        "rev": int(payload.get("revision") or ch.get("revision") or 1),
                        "now": now,
                    },
                )
        elif kind == "dashboard":
            if op == "TOMBSTONE":
                await execute(session, "UPDATE replica_dashboards SET accessible = FALSE, updated_at = :now WHERE center_id = :cid", {"cid": cid, "now": now})
            else:
                await execute(
                    session,
                    """
                    INSERT INTO replica_dashboards (center_id, tenant_id, origin_installation_id, origin_id, name, description, published_revision, document_json, assets_manifest_json, accessible, updated_at)
                    VALUES (:cid, :tid, :oiid, :oid, :name, :desc, :rev, CAST(:doc AS jsonb), '[]'::jsonb, TRUE, :now)
                    ON CONFLICT (center_id) DO UPDATE SET
                        name = EXCLUDED.name, description = EXCLUDED.description, published_revision = EXCLUDED.published_revision,
                        document_json = EXCLUDED.document_json, accessible = TRUE, updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "cid": cid,
                        "tid": tenant_id,
                        "oiid": origin_inst_id,
                        "oid": origin_id,
                        "name": str(payload.get("name") or "Dashboard"),
                        "desc": str(payload.get("description") or ""),
                        "rev": int(payload.get("published_revision") or 1),
                        "doc": canonical_json(payload.get("document") or {}),
                        "now": now,
                    },
                )

    await execute(
        session,
        "UPDATE replica_catalog_state SET applied_revision = :rev, last_applied_at = :now, updated_at = :now WHERE tenant_id = :tid AND origin_installation_id = :oiid",
        {"rev": to_rev, "now": now, "tid": tenant_id, "oiid": origin_inst_id},
    )
    return {"status": "APPLIED", "applied_revision": to_rev}


async def get_checkpoints(session: AsyncSession, *, peer: dict[str, Any]) -> dict[str, Any]:
    state = await fetch_one(
        session,
        "SELECT * FROM replica_catalog_state WHERE tenant_id = :tid AND origin_installation_id = :oiid",
        {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"]},
    )
    checkpoints = await fetch_all(
        session,
        """
        SELECT stream_kind, stream_generation, contiguous_received, contiguous_applied, applied_ranges_json
        FROM replication_checkpoints
        WHERE tenant_id = :tid AND peer_installation_id = :oiid
        ORDER BY stream_kind, stream_generation
        """,
        {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"]},
    )
    return {
        "origin_installation_id": str(peer["origin_installation_id"]),
        "checkpoints": [
            {
                "stream_kind": row["stream_kind"],
                "stream_generation": str(row["stream_generation"]),
                "contiguous_received": int(row["contiguous_received"]),
                "contiguous_applied": int(row["contiguous_applied"]),
                "applied_ranges": list(row.get("applied_ranges_json") or []),
            }
            for row in checkpoints
        ],
        "catalog": {
            "applied_revision": int((state or {}).get("applied_revision") or 0),
            "high_water_seq": int((state or {}).get("high_water_seq") or 0),
            "manifest_checksum": (state or {}).get("manifest_checksum") or "",
            "last_applied_at": (state or {}).get("last_applied_at"),
        },
    }
