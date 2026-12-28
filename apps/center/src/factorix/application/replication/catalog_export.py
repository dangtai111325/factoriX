"""Allowlist-only catalog snapshot & delta export enforcing Edge export_scope before serialization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.application.installation import get_profile
from factorix.modules.common import as_uuid, execute, fetch_all, fetch_one, utcnow
from factorix.modules.model_field_units import strict_units
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def canonical_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def _sanitize_dashboard_document(doc: Any) -> dict[str, Any]:
    """Strip external arbitrary script/http URLs from mirrored dashboard docs while keeping layout/bindings."""
    if not isinstance(doc, dict):
        return {}
    cleaned = json.loads(canonical_json(doc))
    assets: list[dict[str, Any]] = []
    raw_assets = cleaned.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "")
            parsed = urlsplit(url)
            if url.startswith("/") and not parsed.scheme:
                assets.append(item)
        cleaned["assets"] = assets
    return cleaned


def _allowed_resource_set(
    resources_rows: list[dict[str, Any]],
    relations_rows: list[dict[str, Any]],
    export_scope: dict[str, Any],
) -> set[str]:
    all_ids = {str(r["id"]) for r in resources_rows}
    denied = {str(x) for x in (export_scope.get("denied_resource_ids") or [])}
    mode = str(export_scope.get("mode") or "ALL").upper()

    children: dict[str, set[str]] = {}
    for row in resources_rows:
        if row.get("parent_id"):
            children.setdefault(str(row["parent_id"]), set()).add(str(row["id"]))
    for rel in relations_rows:
        if rel.get("relation_code") == "CONTAINS":
            children.setdefault(str(rel["from_id"]), set()).add(str(rel["to_id"]))

    def descendants(roots: set[str]) -> set[str]:
        seen: set[str] = set()
        stack = list(roots & all_ids)
        while stack:
            current = stack.pop()
            if current in seen or current not in all_ids:
                continue
            seen.add(current)
            stack.extend(children.get(current, ()))
        return seen

    roots = set(_scope_ids(export_scope))
    included = descendants(roots) if mode == "SELECTED" else all_ids
    # A selected child cannot override an explicit deny on its parent.
    return included - descendants(denied)


def _scope_ids(scope: dict[str, Any]) -> list[str]:
    return sorted({str(x) for x in (scope.get("resource_ids") or [])})


def _restricted(scope: dict[str, Any]) -> bool:
    return scope.get("mode") == "SELECTED" or any(
        scope.get(key) for key in ("denied_resource_ids", "denied_signal_ids", "denied_field_paths")
    )


def _requires_snapshot(scope: dict[str, Any], changes: list[dict[str, Any]]) -> bool:
    # A redacted snapshot reconciles additions AND removals after a scope change,
    # subtree operation or restore. Never post unfiltered journal events in a restricted scope.
    # The connection of a signal lives in a derived COLLECTED_VIA relation. Neither
    # entity delta is sufficient to create or retire a binding on its own.
    return _restricted(scope) or any(
        change["entity_kind"] in {"catalog_snapshot", "signal", "connection", "model"} for change in changes
    )


async def build_catalog_snapshot(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID,
    export_scope: dict[str, Any] | None = None,
    chunk_size: int = 250,
    peer_trust_id: UUID | None = None,
) -> dict[str, Any]:
    """Assemble consistent allowlist-only snapshot chunks without credentials, drafts, or denied items."""
    scope = export_scope or {"mode": "ALL", "resource_ids": [], "denied_resource_ids": [], "denied_signal_ids": [], "denied_field_paths": []}
    denied_signals = {str(x) for x in (scope.get("denied_signal_ids") or [])}
    denied_fields = {str(x) for x in (scope.get("denied_field_paths") or [])}

    rev_row = await fetch_one(
        session,
        "SELECT COALESCE(MAX(seq), 0) AS high_water FROM replica_catalog_changes WHERE tenant_id = :tid",
        {"tid": tenant_id},
    )
    counter_row = await fetch_one(
        session,
        "SELECT current_revision FROM replica_catalog_revision WHERE tenant_id = :tid",
        {"tid": tenant_id},
    )
    # 0 is a real checkpoint: an Edge with an empty journal must still deliver its first delta (rev 1).
    catalog_revision = int((counter_row or {}).get("current_revision") or 0)
    high_water = int((rev_row or {}).get("high_water") or 0)

    rtypes = await fetch_all(
        session,
        """
        SELECT id, key, name, category, schema_json, revision
        FROM resource_types
        WHERE tenant_id = :tid
        ORDER BY key ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    resources = await fetch_all(
        session,
        """
        SELECT id, type_id, parent_id, code, name, description, status, version
        FROM resources
        WHERE tenant_id = :tid AND status <> 'ARCHIVED'
        ORDER BY code ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    relations = await fetch_all(
        session,
        """
        SELECT rr.id, rr.from_id, rr.to_id, rt.code AS relation_code, rr.valid_from, rr.valid_to
        FROM resource_relations rr
        JOIN relation_types rt ON rt.id = rr.relation_type_id
        WHERE rr.tenant_id = :tid AND rr.valid_to IS NULL
        ORDER BY rr.id ASC
        """,
        {"tid": tenant_id},
    )

    allowed_res = _allowed_resource_set(resources, relations, scope)
    parent_by_child: dict[str, str] = {}
    for r in resources:
        if r.get("parent_id"):
            f_id, t_id = str(r["parent_id"]), str(r["id"])
            if f_id in allowed_res and t_id in allowed_res:
                parent_by_child[t_id] = f_id
    for rel in relations:
        if str(rel["relation_code"]) == "CONTAINS":
            f_id, t_id = str(rel["from_id"]), str(rel["to_id"])
            if f_id in allowed_res and t_id in allowed_res:
                parent_by_child[t_id] = f_id

    type_keys = {str(rt["id"]): str(rt["key"]) for rt in rtypes}
    safe_resources = [
        {
            "origin_id": str(r["id"]),
            "origin_type_id": str(r["type_id"]),
            "origin_parent_id": parent_by_child.get(str(r["id"])),
            "type_key": type_keys.get(str(r["type_id"]), "CUSTOM"),
            "code": str(r["code"]),
            "name": str(r["name"]),
            "description": str(r.get("description") or ""),
            "status": str(r.get("status") or "ACTIVE"),
            "revision": int(r.get("version") or 1),
        }
        for r in resources
        if str(r["id"]) in allowed_res
    ]

    omitted_relations = 0
    safe_relations: list[dict[str, Any]] = []
    for rel in relations:
        f_id, t_id = str(rel["from_id"]), str(rel["to_id"])
        if f_id in allowed_res and t_id in allowed_res:
            safe_relations.append(
                {
                    "origin_id": str(rel["id"]),
                    "from_kind": "resource",
                    "to_kind": "resource",
                    "from_origin_id": f_id,
                    "to_origin_id": t_id,
                    "relation_code": str(rel["relation_code"]),
                    "valid_from": rel["valid_from"].isoformat() if hasattr(rel.get("valid_from"), "isoformat") else rel.get("valid_from"),
                    "valid_to": None,
                }
            )
        else:
            omitted_relations += 1

    # Connections: redacted summary only (NO config_json, NO secret_ref, NO endpoints/passwords)
    conns = await fetch_all(
        session,
        """
        SELECT id, name, protocol, status, health, last_success_at, version
        FROM connections
        WHERE tenant_id = :tid AND status <> 'ARCHIVED'
        ORDER BY name ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    safe_connections = [
        {
            "origin_id": str(c["id"]),
            "name": str(c["name"]),
            "protocol": str(c["protocol"]),
            "status": str(c["status"]),
            "health": str(c.get("health") or "UNKNOWN"),
            "last_success_at": c["last_success_at"].isoformat() if hasattr(c.get("last_success_at"), "isoformat") else c.get("last_success_at"),
            "version": int(c.get("version") or 1),
        }
        for c in conns
    ]

    signals = await fetch_all(
        session,
        """
        SELECT id, resource_id, key, display_name, data_type, unit, expected_interval_ms, status, version
        FROM signal_definitions
        WHERE tenant_id = :tid AND status <> 'ARCHIVED'
        ORDER BY key ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    safe_signals = [
        {
            "origin_id": str(s["id"]),
            "origin_resource_id": str(s["resource_id"]),
            "key": str(s["key"]),
            "display_name": str(s["display_name"]),
            "data_type": str(s["data_type"]),
            "unit": s.get("unit"),
            "expected_interval_ms": s.get("expected_interval_ms"),
            "status": str(s.get("status") or "ACTIVE"),
            "version": int(s.get("version") or 1),
            "history_capable": True,
        }
        for s in signals
        if str(s["resource_id"]) in allowed_res and str(s["id"]) not in denied_signals
    ]

    if peer_trust_id is not None:
        from .external_export import mark_exportable_sources

        await mark_exportable_sources(session, tenant_id, origin_installation_id, peer_trust_id, catalog_revision, safe_signals, safe_resources)

        from .model_result_consent import annotate

        await annotate(session,tenant_id,origin_installation_id,peer_trust_id,catalog_revision,safe_signals,safe_resources)

    # Models: redact private/constant spec internals; keep only schema fields minus denied field paths
    models = await fetch_all(
        session,
        """
        SELECT id, resource_id, display_name AS name, status, version, spec_json
        FROM output_groups
        WHERE tenant_id = :tid AND status <> 'ARCHIVED'
        ORDER BY display_name ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    safe_models: list[dict[str, Any]] = []
    for m in models:
        res_id = str(m.get("resource_id") or "")
        if res_id and res_id not in allowed_res:
            continue
        spec = m.get("spec_json")
        if isinstance(spec, str):
            try:
                spec = json.loads(spec)
            except ValueError:
                spec = {}
        spec = spec if isinstance(spec, dict) else {}
        raw_fields = spec.get("fields") if isinstance(spec.get("fields"), list) else []
        if not raw_fields and isinstance(spec.get("root"), dict):
            from factorix.modules import storage_bindings as SB

            raw_fields = [
                {"path": lf["path"], "data_type": lf.get("data_type") or lf.get("value_type") or "float64", "unit": lf.get("unit")}
                for lf in SB.model_leaf_fields(spec)
            ]
        units = strict_units(spec)
        filtered_fields = [
            {"path": str(f.get("path") or ""), "data_type": str(f.get("data_type") or "float64"),
             "unit": units.get(str(f.get("path") or "").lstrip("/"), f.get("unit"))}
            for f in raw_fields
            if isinstance(f, dict) and str(f.get("path") or "") and str(f.get("path")) not in denied_fields
        ]
        safe_models.append(
            {
                "origin_id": str(m["id"]),
                "origin_resource_id": res_id or None,
                "name": str(m["name"]),
                "status": str(m.get("status") or "ACTIVE"),
                "schema_version": int(spec.get("schema_version") or 1),
                "fields": filtered_fields,
                "safe_spec": {"output_policy": spec.get("output_policy") or "LATEST"},
                "revision": int(m.get("version") or 1),
            }
        )

    if peer_trust_id is not None and safe_models:
        from .model_export import mark_model_fields

        await mark_model_fields(session,tenant_id,origin_installation_id,peer_trust_id,catalog_revision,
                                safe_models,safe_signals,safe_resources)

    # Safe cross-entity relations (origin-attributed, allowlist scoped): signal -> connection and
    # signal -> model. Stable relation origin IDs let snapshots/deltas refresh the same mapped rows.
    safe_signal_ids = {str(item["origin_id"]) for item in safe_signals}
    safe_connection_ids = {str(item["origin_id"]) for item in safe_connections}
    safe_model_ids = {str(item["origin_id"]) for item in safe_models}

    binding_rows = await fetch_all(
        session,
        """
        SELECT b.id AS origin_id, b.signal_id, aj.connection_id
        FROM signal_bindings b
        JOIN signal_definitions sd ON sd.id = b.signal_id
        JOIN source_fields sf ON sf.id = b.source_field_id
        JOIN acquisition_jobs aj ON aj.id = sf.acquisition_job_id
        JOIN connections c ON c.id = aj.connection_id
        WHERE b.valid_to IS NULL
          AND sd.tenant_id = :tid
          AND sd.status <> 'ARCHIVED'
          AND c.tenant_id = :tid
          AND c.status <> 'ARCHIVED'
        ORDER BY b.id ASC
        """,
        {"tid": tenant_id},
    )
    seen_collected: set[tuple[str, str]] = set()
    for bind in binding_rows:
        signal_id = str(bind.get("signal_id") or "")
        connection_id = str(bind.get("connection_id") or "")
        if signal_id not in safe_signal_ids or connection_id not in safe_connection_ids:
            continue
        pair = (signal_id, connection_id)
        if pair in seen_collected:
            continue
        seen_collected.add(pair)
        safe_relations.append(
            {
                "origin_id": str(bind["origin_id"]),
                "from_kind": "signal",
                "to_kind": "connection",
                "from_origin_id": signal_id,
                "to_origin_id": connection_id,
                "relation_code": "COLLECTED_VIA",
                "valid_from": None,
                "valid_to": None,
            }
        )

    model_ref_rows = await fetch_all(
        session,
        """
        SELECT mr.model_id, mr.ref_id AS signal_id
        FROM model_refs mr
        JOIN output_groups og ON og.id = mr.model_id
        WHERE mr.tenant_id = :tid
          AND og.tenant_id = :tid
          AND og.status <> 'ARCHIVED'
          AND mr.ref_kind = 'signal'
        ORDER BY mr.model_id ASC, mr.ref_id ASC
        """,
        {"tid": tenant_id},
    )
    for ref in model_ref_rows:
        model_id = str(ref.get("model_id") or "")
        signal_id = str(ref.get("signal_id") or "")
        if model_id not in safe_model_ids or signal_id not in safe_signal_ids:
            continue
        relation_origin_id = str(uuid5(NAMESPACE_URL, f"factorix:model_ref:{model_id}:{signal_id}"))
        safe_relations.append(
            {
                "origin_id": relation_origin_id,
                "from_kind": "signal",
                "to_kind": "model",
                "from_origin_id": signal_id,
                "to_origin_id": model_id,
                "relation_code": "USED_IN",
                "valid_from": None,
                "valid_to": None,
            }
        )

    if _restricted(scope):
        # Show connection metadata only for connections used by permitted signals.
        visible_connections = {connection_id for _, connection_id in seen_collected}
        safe_connections = [row for row in safe_connections if row["origin_id"] in visible_connections]

    # Published dashboards ONLY (drafts are never mirrored)
    dashboards = await fetch_all(
        session,
        """
        SELECT d.id, d.name, d.description, d.published_revision, dr.document_json
        FROM dashboards d
        JOIN dashboard_revisions dr ON dr.dashboard_id = d.id AND dr.revision = d.published_revision
        WHERE d.tenant_id = :tid AND d.published_revision IS NOT NULL AND d.archived_at IS NULL
        ORDER BY d.name ASC, d.id ASC
        """,
        {"tid": tenant_id},
    )
    safe_dashboards = [
        {
            "origin_id": str(d["id"]),
            "name": str(d["name"]),
            "description": str(d.get("description") or ""),
            "published_revision": int(d["published_revision"]),
            "document": _sanitize_dashboard_document(d.get("document_json")),
            "assets_manifest": [],
        }
        for d in dashboards
    ]

    # Storage inventory with real retention, schema columns/tags, and recorded source counts (EDGE-014)
    storage_ds = await fetch_all(
        session,
        """
        SELECT id, COALESCE(NULLIF(display_name, ''), physical_name) AS name, object_type AS kind,
               physical_db, physical_name, schema_json, tags_json
        FROM storage_objects
        WHERE tenant_id = :tid AND status <> 'PURGED'
        ORDER BY name ASC, id ASC
        """,
        {"tid": tenant_id},
    )
    binding_rows = await fetch_all(
        session,
        """
        SELECT physical_db, physical_subtable, COUNT(*) AS cnt
        FROM storage_bindings
        WHERE tenant_id = :tid AND status = 'ACTIVE'
        GROUP BY physical_db, physical_subtable
        """,
        {"tid": tenant_id},
    )
    binding_counts = {(str(b["physical_db"]), str(b["physical_subtable"])): int(b["cnt"] or 0) for b in binding_rows}
    safe_storage = []
    for st in storage_ds:
        sjson = dict(st.get("schema_json") or {}) if isinstance(st.get("schema_json"), dict) else {}
        ret_days = sjson.get("retention_days") or sjson.get("keep_days")
        safe_storage.append(
            {
                "origin_id": str(st["id"]),
                "kind": str(st.get("kind") or "dataset"),
                "logical_name": str(st["name"]),
                "schema": sjson,
                "retention_days": int(ret_days) if ret_days is not None else None,
                "size_bytes": None,
                "recorded_sources_count": binding_counts.get((str(st.get("physical_db") or ""), str(st.get("physical_name") or "")), 0),
            }
        )

    if _restricted(scope):
        # Whole documents and storage schemas can embed labels, IDs and expressions
        # from outside the selected branch. They have no independent allowlist.
        safe_dashboards = []
        safe_storage = []

    safe_types = [
        {
            "origin_id": str(rt["id"]),
            "key": str(rt["key"]),
            "name": str(rt["name"]),
            "category": str(rt["category"]),
            "schema": dict(rt.get("schema_json") or {}),
            "revision": int(rt.get("revision") or 1),
        }
        for rt in rtypes
    ]

    # Split snapshot into truly bounded chunks respecting BOTH chunk_size and max_chunk_bytes (EDGE-012, R18)
    snapshot_id = uuid4()
    max_chunk_bytes = 512 * 1024
    buckets: list[tuple[str, list[dict[str, Any]]]] = [
        ("resource_types", safe_types),
        ("resources", safe_resources),
        ("relations", safe_relations),
        ("connections", safe_connections),
        ("signals", safe_signals),
        ("models", safe_models),
        ("dashboards", safe_dashboards),
        ("storage_inventory", safe_storage),
    ]

    def _empty_chunk() -> dict[str, Any]:
        return {
            "resource_types": [],
            "resources": [],
            "relations": [],
            "connections": [],
            "signals": [],
            "models": [],
            "dashboards": [],
            "storage_inventory": [],
            "omitted_relations_count": omitted_relations,
        }

    chunks: list[dict[str, Any]] = []
    manifest_digest = hashlib.sha256(b"[")
    count_limit = max(1, int(chunk_size))

    def append_chunk(entries: list[tuple[str, dict[str, Any]]]) -> None:
        payload = _empty_chunk()
        for kind, item in entries:
            payload[kind].append(item)
        encoded = canonical_json(payload).encode("utf-8")
        if len(encoded) > max_chunk_bytes:
            if len(entries) <= 1:
                kind = entries[0][0] if entries else "metadata"
                raise AppError(422, "CATALOG_ITEM_TOO_LARGE", f"Catalog {kind} item exceeds the chunk payload limit.")
            middle = len(entries) // 2
            del encoded, payload
            append_chunk(entries[:middle])
            append_chunk(entries[middle:])
            return
        if chunks:
            manifest_digest.update(b",")
        manifest_digest.update(encoded)
        chunks.append({
            "chunk_index": len(chunks),
            "chunk_hash": hashlib.sha256(encoded).hexdigest(),
            "payload": payload,
        })

    pending: list[tuple[str, dict[str, Any]]] = []
    for kind, items in buckets:
        for item in items:
            pending.append((kind, item))
            if len(pending) == count_limit:
                append_chunk(pending)
                pending.clear()
    if pending or not chunks:
        append_chunk(pending)
    manifest_digest.update(b"]")

    manifest = {
        "snapshot_id": str(snapshot_id),
        "origin_installation_id": str(origin_installation_id),
        "origin_tenant_id": str(tenant_id),
        "scope_revision": int(scope.get("scope_revision") or 1),
        "sharing": {
            "mode": scope.get("mode", "ALL"),
            "resource_ids": _scope_ids(scope) if scope.get("mode") == "SELECTED" else [],
            "restricted": _restricted(scope),
        },
        "catalog_revision": catalog_revision,
        "high_water_seq": high_water,
        "schema_version": 1,
        "chunk_count": len(chunks),
        "counts_by_kind": {
            "resource_types": len(safe_types),
            "resources": len(safe_resources),
            "relations": len(safe_relations),
            "connections": len(safe_connections),
            "signals": len(safe_signals),
            "models": len(safe_models),
            "dashboards": len(safe_dashboards),
            "storage_inventory": len(safe_storage),
            "omitted_relations": omitted_relations,
        },
        "content_hash": manifest_digest.hexdigest(),
    }

    for chunk in chunks:
        chunk["manifest"] = manifest
    return {"manifest": manifest, "chunks": chunks}


async def record_catalog_change(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    entity_kind: str,
    entity_id: UUID,
    operation: str,
    payload: dict[str, Any],
) -> int:
    """Append an ordered catalog delta inside the active domain transaction.

    The per-tenant counter row is locked by the UPSERT, so two concurrent writers always get
    distinct, contiguous revisions (EDGE-030). The counter advances in the same transaction as
    the journal row: a rollback releases both.
    """
    row = await fetch_one(
        session,
        """
        INSERT INTO replica_catalog_revision (tenant_id, current_revision, updated_at)
        VALUES (:tid, 1, :now)
        ON CONFLICT (tenant_id) DO UPDATE SET
            current_revision = replica_catalog_revision.current_revision + 1,
            updated_at = EXCLUDED.updated_at
        RETURNING current_revision
        """,
        {"tid": tenant_id, "now": utcnow()},
    )
    rev = int((row or {}).get("current_revision") or 0)
    if rev <= 0:
        raise RuntimeError("catalog revision allocation returned no revision")
    await execute(
        session,
        """
        INSERT INTO replica_catalog_changes (tenant_id, revision, entity_kind, entity_id, operation, payload_json, payload_hash, created_at)
        VALUES (:tid, :rev, :kind, :eid, :op, CAST(:payload AS jsonb), :phash, :now)
        """,
        {
            "tid": tenant_id,
            "rev": rev,
            "kind": entity_kind,
            "eid": entity_id,
            "op": operation,
            "payload": canonical_json(payload),
            "phash": canonical_hash(payload),
            "now": utcnow(),
        },
    )
    return rev


async def emit_catalog_change_safely(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    entity_kind: str,
    entity_id: UUID,
    operation: str = "UPSERT",
    payload: dict[str, Any] | None = None,
) -> int:
    """Require the journal entry and domain mutation to commit or roll back together."""
    try:
        return await record_catalog_change(
            session,
            tenant_id=tenant_id,
            entity_kind=entity_kind,
            entity_id=entity_id,
            operation=operation,
            payload=dict(payload or {}),
        )
    except Exception as exc:
        raise AppError(
            503,
            "CATALOG_WRITE_FAILED",
            "The catalog change could not be recorded. No changes were saved.",
            retryable=True,
        ) from exc


def _require_catalog_ack(response: Any, revision: int) -> None:
    """A staged chunk or an unrelated successful response is not an applied revision."""
    if isinstance(response, dict):
        applied = response.get("applied_revision")
        status = response.get("status")
        if type(applied) is int and (
            (status == "APPLIED" and applied == revision)
            or (status == "DUPLICATE_APPLIED" and applied >= revision)
        ):
            return
    raise AppError(502, "CATALOG_ACK_MISMATCH", "Center did not confirm the requested catalog revision.")


async def push_catalog_snapshot_from_edge(session: AsyncSession) -> dict[str, Any]:
    """Export permitted catalog snapshot from local Edge and push over pinned HTTPS to Center."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        raise AppError(403, "ROLE_NOT_SUPPORTED", "Only EDGE pushes catalog snapshots.")
    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None:
        raise AppError(409, "NOT_PAIRED", "Edge must be paired to push catalog.")
    if trust.get("security_suspended") or trust.get("sync_paused"):
        raise AppError(409, "SYNC_PAUSED", "Check the pairing and resume synchronization before sending the catalog.")

    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    snapshot = await build_catalog_snapshot(
        session,
        tenant_id=as_uuid(trust["tenant_id"]),
        origin_installation_id=as_uuid(profile["installation_id"]),
        export_scope=dict(trust.get("export_scope_json") or {}),
        peer_trust_id=as_uuid(trust["id"]),
    )
    last_resp: dict[str, Any] = {}
    for chunk in snapshot["chunks"]:
        status, body, _ = await fetch_peer_json(
            str(trust["peer_endpoint"]),
            "/api/v1/replication/catalog/snapshot",
            method="POST",
            json_body=chunk,
            headers={"Authorization": f"Bearer {token}"},
            expected_fingerprint=str(trust["peer_tls_fingerprint"]),
            timeout_s=15.0,
        )
        if status >= 400:
            err = (body.get("error") or {}) if isinstance(body, dict) else {}
            raise AppError(502, str(err.get("code") or "CATALOG_PUSH_FAILED"), str(err.get("message") or f"Center returned {status}"))
        last_resp = body
    cat_rev = int(snapshot["manifest"]["catalog_revision"])
    _require_catalog_ack(last_resp, cat_rev)
    await execute(
        session,
        "UPDATE peer_trust SET last_pushed_catalog_rev = GREATEST(COALESCE(last_pushed_catalog_rev, 0), :rev) WHERE id = :id",
        {"rev": cat_rev, "id": trust["id"]},
    )
    return last_resp


@dataclass
class EdgeCatalogWorker:
    """Reconcile once per leader and trust, including same-revision schema upgrades.

    A previous release may have acknowledged the same business revision without
    derived relations. Keep retries bounded and independent of Live and history.
    """

    active_peer: str | None = None
    retry_at: float = 0.0
    retry_delay: float = 1.0

    async def __call__(self, session: AsyncSession) -> int:
        if monotonic() < self.retry_at:
            return 0
        try:
            sent = await run_edge_catalog_sync_cycle(session, worker=self)
        except Exception:
            self.retry_at = monotonic() + self.retry_delay
            self.retry_delay = min(60.0, self.retry_delay * 2)
            raise
        self.retry_at = 0.0
        self.retry_delay = 1.0
        return sent


async def run_edge_catalog_sync_cycle(session: AsyncSession, *, worker: EdgeCatalogWorker | None = None) -> int:
    """Push an authorized baseline before subsequent catalog changes (EDGE-011)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return 0
    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None or trust.get("sync_paused") or trust.get("security_suspended"):
        return 0
    if worker is not None and worker.active_peer != str(trust["id"]):
        await push_catalog_snapshot_from_edge(session)
        await session.commit()
        worker.active_peer = str(trust["id"])
        return 1
    last_rev = int(trust.get("last_pushed_catalog_rev") or 0)
    changes = await fetch_all(
        session,
        """
        SELECT revision, entity_kind, entity_id, operation, payload_json
        FROM replica_catalog_changes
        WHERE tenant_id = :tid AND revision > :rev
        ORDER BY revision ASC LIMIT 200
        """,
        {"tid": trust["tenant_id"], "rev": last_rev},
    )
    if not changes:
        return 0
    scope = dict(trust.get("export_scope_json") or {})
    if _requires_snapshot(scope, changes):
        await push_catalog_snapshot_from_edge(session)
        await session.commit()
        return len(changes)
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    expected = last_rev + 1
    contiguous: list[dict[str, Any]] = []
    for c in changes:
        if int(c["revision"]) != expected + len(contiguous):
            break
        contiguous.append(c)
    if not contiguous:
        return 0  # the next revision is still uncommitted; retry on the next cycle
    deltas = [
        {
            "revision": int(c["revision"]),
            "entity_kind": str(c["entity_kind"]),
            "entity_id": str(c["entity_id"]),
            "operation": str(c["operation"]),
            "payload": dict(c.get("payload_json") or {}),
        }
        for c in contiguous
    ]
    from_rev = int(contiguous[0]["revision"])
    to_rev = int(contiguous[-1]["revision"])
    code, _body, _ = await fetch_peer_json(
        str(trust["peer_endpoint"]),
        "/api/v1/replication/catalog/deltas",
        method="POST",
        json_body={"from_revision": from_rev, "to_revision": to_rev, "scope_revision": int(scope.get("scope_revision") or 1), "changes": deltas},
        headers={"Authorization": f"Bearer {token}"},
        expected_fingerprint=str(trust["peer_tls_fingerprint"]),
        timeout_s=10.0,
    )
    if code == 200:
        _require_catalog_ack(_body, to_rev)
        max_rev = to_rev
        await execute(
            session,
            "UPDATE peer_trust SET last_pushed_catalog_rev = GREATEST(COALESCE(last_pushed_catalog_rev, 0), :rev) WHERE id = :id",
            {"rev": max_rev, "id": trust["id"]},
        )
        await session.commit()
        return len(deltas)
    if code in {409, 412}:
        await push_catalog_snapshot_from_edge(session)
        await session.commit()
        return len(deltas)
    return 0
