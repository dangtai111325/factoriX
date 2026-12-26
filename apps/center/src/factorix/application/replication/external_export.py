"""Explicit per-peer consent to forward an Edge asset or signal outside FactoriX."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.policy import resolve_effective_mode
from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.errors import AppError


async def _owner_context(session, tenant, *, lock=False):
    row = await fetch_one(session, """
        SELECT pt.id AS trust, pt.peer_installation_id AS recipient, pt.key_version,
               ip.installation_id AS origin, pt.export_scope_json AS scope,
               COALESCE(g.active_epoch,1) AS epoch, COALESCE(p.revision,1) AS policy_revision,
               p.default_mode, p.rules_json
          FROM installation_profile ip JOIN peer_trust pt ON pt.tenant_id=:tenant
          LEFT JOIN telemetry_generations g ON g.tenant_id=pt.tenant_id
          LEFT JOIN sync_policies p ON p.tenant_id=pt.tenant_id AND p.origin_installation_id=ip.installation_id
         WHERE ip.singleton_id=1 AND ip.role='EDGE' AND pt.direction='EDGE_TO_CENTER' AND pt.peer_role='CENTER'
           AND pt.state='ACTIVE' AND pt.revoked_at IS NULL AND NOT pt.security_suspended
           AND (pt.expires_at IS NULL OR pt.expires_at>now())
         ORDER BY pt.key_version DESC LIMIT 1
    """ + (" FOR UPDATE OF pt" if lock else ""), {"tenant": tenant})
    if row and (not isinstance(row["scope"], dict) or row["scope"].get("mode", "ALL") not in {"ALL", "SELECTED"}):
        return None
    if row:
        row["scope_revision"] = int(row["scope"].get("scope_revision") or 1)
    return row


_BINDINGS = """
    g.tenant_id=:tenant AND g.peer_trust_id=:trust AND g.peer_installation_id=:recipient
    AND g.origin_installation_id=:origin AND g.peer_key_version=:key_version AND g.origin_epoch=:epoch
    AND g.policy_revision=:policy_revision AND g.scope_revision=:scope_revision
"""


async def _sources(session, tenant, ctx, *, kind, q, after, source_id, limit, ids=None, enabled_only=False):
    if kind not in {"asset", "signal", "model_field"}:
        raise AppError(422, "INVALID_EXPORT_KIND", "Invalid external export source kind.")
    params = {**ctx, "tenant": tenant, "kind": kind, "q": q, "after": after, "sid": source_id, "limit": limit, "ids":ids,"only":enabled_only}
    # Both projections use the original asset tree. Asset grants do not inherit to a child or its signals.
    projection = """
        SELECT t.id,t.name AS display_name,t.code AS key,t.ancestry,t.labels FROM tree t
    """ if kind == "asset" else """
        SELECT s.id,s.display_name,s.key,t.ancestry,t.labels || s.display_name::text AS labels
          FROM signal_definitions s JOIN tree t ON t.id=s.resource_id
         WHERE s.tenant_id=:tenant AND s.status='ACTIVE'
    """
    if kind == "model_field":
        projection = """
          SELECT i.point_id AS id,g.display_name || ' / ' || i.field_path AS display_name,i.field_path AS key,
                 COALESCE(t.ancestry,ARRAY[]::uuid[]) AS ancestry,
                 COALESCE(t.labels,ARRAY[]::text[]) || ARRAY[g.display_name::text,i.field_path] AS labels,
                 i.model_id,i.field_path,i.data_type,g.version AS schema_revision,p.allow_aggregate_only,
                 ARRAY(SELECT ref_id FROM model_refs WHERE tenant_id=i.tenant_id AND model_id=i.model_id AND ref_kind='signal') AS deps,
                 ARRAY(SELECT ref_id FROM model_refs WHERE tenant_id=i.tenant_id AND model_id=i.model_id AND ref_kind='resource') AS assets
            FROM integration_model_fields i JOIN output_groups g ON g.id=i.model_id AND g.tenant_id=i.tenant_id
            JOIN integration_model_publications p ON p.tenant_id=i.tenant_id AND p.model_id=i.model_id
             AND p.field_id=i.field_id AND p.schema_revision=g.version
            LEFT JOIN tree t ON t.id=g.resource_id
           WHERE i.tenant_id=:tenant AND i.active AND NOT i.replica AND i.schema_revision=g.version
             AND g.status='ACTIVE' AND (g.resource_id IS NULL OR t.id IS NOT NULL)
        """
    version_check = " AND g.model_schema_revision=s.schema_revision " if kind == "model_field" else ""
    return await fetch_all(session, """
        WITH RECURSIVE tree AS (
            SELECT r.id,r.name,r.code,ARRAY[r.id] AS ancestry,ARRAY[r.name::text] AS labels
              FROM resources r WHERE r.tenant_id=:tenant AND r.parent_id IS NULL AND r.status='ACTIVE' AND r.archived_at IS NULL
            UNION ALL
            SELECT r.id,r.name,r.code,t.ancestry || r.id,t.labels || r.name::text FROM resources r JOIN tree t ON r.parent_id=t.id
             WHERE r.tenant_id=:tenant AND r.status='ACTIVE' AND r.archived_at IS NULL AND NOT r.id=ANY(t.ancestry)
        ), sources AS (""" + projection + """)
        SELECT s.*,g.source_id IS NOT NULL AS enabled FROM sources s
        LEFT JOIN edge_external_export_grants g ON g.source_kind=:kind AND g.source_id=s.id AND
    """ + _BINDINGS + version_check + """
         WHERE (NOT :only OR g.source_id IS NOT NULL) AND (CAST(:ids AS uuid[]) IS NULL OR s.id=ANY(CAST(:ids AS uuid[])))
           AND (CAST(:sid AS uuid) IS NULL OR s.id=:sid) AND (CAST(:after AS uuid) IS NULL OR s.id>:after)
           AND (:q='' OR strpos(lower(s.key),lower(:q))>0 OR strpos(lower(s.display_name),lower(:q))>0
                OR strpos(lower(array_to_string(s.labels,' / ')),lower(:q))>0)
         ORDER BY s.id LIMIT :limit
    """, params)


def _shareable(ctx, row, kind):
    chain = [str(item) for item in reversed(row["ancestry"])]
    if kind == "model_field":
        return all(resolve_effective_mode(
            export_scope=ctx["scope"], policy={**ctx, "origin_installation_id": str(ctx["origin"])},
            resource_id=chain[0] if chain else None, ancestor_resource_ids=chain[1:], source_kind="model",
            source_id=str(row["model_id"]), field_path=path,
        )[0] in {"LATEST", "FULL_HISTORY"} for path in (None,row["field_path"],row["field_path"].replace("/", ".")))
    mode, _ = resolve_effective_mode(
        export_scope=ctx["scope"], policy={**ctx, "origin_installation_id": str(ctx["origin"])},
        resource_id=chain[0], ancestor_resource_ids=chain[1:], source_kind="resource" if kind == "asset" else "signal", source_id=str(row["id"]),
    )
    return mode in {"LATEST", "FULL_HISTORY"}


def _summary(ctx, kind, source_id, enabled):
    return {f"{kind}_id": str(source_id), "enabled": enabled, "peer_installation_id": str(ctx["recipient"]),
            "origin_epoch": ctx["epoch"], "policy_revision": ctx["policy_revision"]}


async def list_owner_grants(session: AsyncSession, *, tenant_id: UUID, q: str = "", limit: int = 50, kind: str = "signal", after: UUID | None = None) -> list[dict]:
    if not 1 <= limit <= 201 or len(q) > 256:
        raise AppError(422, "INVALID_FILTER", "Invalid owner source search.")
    ctx = await _owner_context(session, tenant_id)
    if ctx is None:
        return []
    result = []
    while len(result) < limit:
        rows = await _sources(session, tenant_id, ctx, kind=kind, q=q, after=after, source_id=None, limit=200)
        for row in rows:
            if _shareable(ctx, row, kind):
                result.append({**_summary(ctx, kind, row["id"], row["enabled"]), "label": row["display_name"],
                               "path": " / ".join(row["labels"]),
                               **({"model_id":str(row["model_id"]),"field_path":row["field_path"],
                                   "schema_revision":row["schema_revision"]} if kind=="model_field" else {})})
                if len(result) == limit:
                    return result
        if len(rows) < 200:
            break
        after = rows[-1]["id"]
    return result


async def set_owner_grant(
    session: AsyncSession, *, tenant_id: UUID, signal_id: UUID | None = None, asset_id: UUID | None = None,
    model_field_id: UUID | None = None, expected_schema_revision: int | None = None, enabled: bool,
    expected_peer_installation_id: UUID, expected_origin_epoch: int, expected_policy_revision: int,
) -> dict:
    """Caller must authorize the Edge administrator, audit and commit this transaction."""
    selected = [(kind,val) for kind,val in (("signal",signal_id),("asset",asset_id),("model_field",model_field_id)) if val is not None]
    if len(selected) != 1:
        raise AppError(422, "INVALID_EXTERNAL_EXPORT", "Select exactly one source.")
    kind, source_id = selected[0]
    return await _decide(session, tenant_id, kind, [source_id], enabled, expected_peer_installation_id,
                         expected_origin_epoch, expected_policy_revision, expected_schema_revision, batch=False)


async def set_signal_grants(session: AsyncSession, *, tenant_id: UUID, signal_ids: list[UUID], enabled: bool,
                            peer_installation_id: UUID, origin_epoch: int, policy_revision: int) -> dict:
    """Require a reviewed transition for every item. One conflict rejects the whole batch."""
    if not 1 <= len(signal_ids) <= 100 or len(set(signal_ids)) != len(signal_ids):
        raise AppError(422, "INVALID_EXTERNAL_EXPORT", "Select 1 to 100 distinct signals.")
    return await _decide(session, tenant_id, "signal", signal_ids, enabled, peer_installation_id,
                         origin_epoch, policy_revision, None, batch=True)


async def _decide(session, tenant_id, kind, ids, enabled, expected_peer_installation_id,
                  expected_origin_epoch, expected_policy_revision, expected_schema_revision, *, batch):
    from .catalog_export import record_catalog_change

    if type(enabled) is not bool:
        raise AppError(422, "INVALID_EXTERNAL_EXPORT", "An explicit boolean decision is required.")
    ctx = await _owner_context(session, tenant_id, lock=True)
    if (not ctx or ctx["recipient"] != expected_peer_installation_id or ctx["epoch"] != expected_origin_epoch
            or ctx["policy_revision"] != expected_policy_revision):
        raise AppError(409, "EXPORT_CONTEXT_CHANGED", "Peer, epoch or policy changed. Reload before retrying.")
    rows = await _sources(session, tenant_id, ctx, kind=kind, q="", after=None, source_id=None,
                          ids=ids, limit=len(ids))
    if {r["id"] for r in rows} != set(ids) or (enabled and not all(_shareable(ctx,r,kind) for r in rows)):
        raise AppError(404, "NOT_AVAILABLE", "Source is not available for this peer.")
    if kind == "model_field" and rows[0]["schema_revision"] != expected_schema_revision:
        raise AppError(409, "MODEL_REVISION_CHANGED", "The Model changed. Reload before approving.")
    result = {**_summary(ctx, kind, ids[0], enabled), "catalog_revision": None}
    if batch:
        del result["signal_id"]
        result["signal_ids"] = [str(sid) for sid in ids]
    if any(row["enabled"] == enabled for row in rows):
        if batch:
            raise AppError(409, "EXPORT_STATE_CHANGED", "A sharing decision changed. Reload before retrying.")
        return result
    params = {**ctx, "tenant": tenant_id, "kind": kind, "ids": ids}
    revision = await record_catalog_change(session, tenant_id=tenant_id, entity_kind="catalog_snapshot",
                                           entity_id=ctx["trust"], operation="UPSERT", payload={"refresh": True})
    await execute(session, """DELETE FROM edge_external_export_grants
        WHERE tenant_id=:tenant AND peer_trust_id=:trust AND source_id=ANY(CAST(:ids AS uuid[])) AND source_kind=:kind""", params)
    if enabled:
        await execute(session, """
            INSERT INTO edge_external_export_grants(tenant_id,peer_trust_id,origin_installation_id,
                peer_installation_id,peer_key_version,origin_epoch,policy_revision,scope_revision,source_kind,source_id,catalog_revision,model_schema_revision)
            SELECT :tenant,:trust,:origin,:recipient,:key_version,:epoch,:policy_revision,:scope_revision,:kind,sid,:rev,:model_rev
              FROM unnest(CAST(:ids AS uuid[])) AS signals(sid)
        """, {**params, "rev": revision, "model_rev":expected_schema_revision})
    result["catalog_revision"] = revision
    return result


async def mark_exportable_sources(session, tenant, origin, trust_id, revision, signals, assets):
    """Mark only owner-authorized entries already admitted by the normal catalog projection."""
    ctx = await _owner_context(session, tenant)
    if not ctx or ctx["trust"] != trust_id or ctx["origin"] != origin:
        return
    allowed = await fetch_all(session, "SELECT g.source_kind,g.source_id FROM edge_external_export_grants g WHERE "
                              + _BINDINGS + " AND g.catalog_revision<=:rev", {**ctx, "tenant": tenant, "rev": revision})
    allowed_ids = {(row["source_kind"],str(row["source_id"])) for row in allowed}
    for kind, entries in (("signal",signals),("asset",assets)):
        for source in entries:
            if (kind,source["origin_id"]) in allowed_ids and source["status"] == "ACTIVE":
                source["external_export"] = {
                    "version": 1, "recipient": str(ctx["recipient"]), "key_version": ctx["key_version"],
                    "epoch": ctx["epoch"], "policy_revision": ctx["policy_revision"], "scope_revision": ctx["scope_revision"],
                }


def _claims(signals, *, recipient, key_version, scope_revision):
    """Return one consistent declaration from hashed rows; malformed or mixed claims deny the set."""
    ids = set()
    fence = None
    for signal in signals:
        marker = signal.get("external_export")
        if marker is None:
            continue
        if (not isinstance(marker, dict) or type(marker.get("version")) is not int or marker["version"] != 1
                or marker.get("recipient") != str(recipient)
                or type(marker.get("key_version")) is not int or marker["key_version"] != key_version
                or type(marker.get("scope_revision")) is not int or marker["scope_revision"] != scope_revision
                or any(type(marker.get(k)) is not int or marker[k] < 1 for k in ("epoch", "policy_revision"))
                or signal.get("status") != "ACTIVE"):
            return set(), None
        current = (marker["epoch"], marker["policy_revision"])
        if fence is not None and fence != current:
            return set(), None
        fence = current
        try:
            ids.add(UUID(str(signal["origin_id"])))
        except (KeyError,ValueError):
            return set(), None
    return ids, fence


async def install_export_snapshot(session, *, peer, tenant, origin, otid, revision, scope_revision, signals, assets=(), models=()):
    """Replace the owner's declaration inside the same transaction as catalog activation."""
    from .catalog_export import canonical_hash

    params = {"tenant": tenant, "origin": origin, "otid": otid}
    # Only the exact authenticated current Center-side trust may create an affirmative decision.
    current = await fetch_one(session, """
        SELECT pt.id,pt.key_version,ip.installation_id AS recipient
          FROM peer_trust pt JOIN fleet_installations f ON pt.fleet_installation_id=f.id
           AND f.tenant_id=pt.tenant_id AND f.origin_installation_id=pt.peer_installation_id
           AND f.origin_tenant_id=pt.peer_tenant_id
          CROSS JOIN installation_profile ip
         WHERE pt.tenant_id=:tenant AND pt.peer_installation_id=:origin AND pt.peer_tenant_id=:otid
           AND pt.direction='CENTER_TO_EDGE' AND pt.peer_role='EDGE' AND pt.state='ACTIVE'
           AND pt.revoked_at IS NULL AND NOT pt.security_suspended AND NOT pt.sync_paused
           AND (pt.expires_at IS NULL OR pt.expires_at>now())
           AND ip.singleton_id=1 AND ip.role='CENTER' AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
         ORDER BY pt.key_version DESC LIMIT 1 FOR SHARE OF pt
    """, params)
    approved = {}
    fence = None
    if current and peer.get("peer_trust_id") == current["id"] and peer.get("key_version") == current["key_version"]:
        from itertools import chain

        from .model_export import declarations, valid_policy

        from .model_result_consent import declarations as result_declarations

        fields = declarations(models)
        consents = result_declarations(signals,assets)
        accepted, fence = _claims(chain(signals, assets, fields, consents), recipient=current["recipient"], key_version=current["key_version"],
                                  scope_revision=scope_revision)
        if accepted:
            if any(not valid_policy(f["policy"]) for f in fields) or len({f["origin_id"] for f in fields}) != len(fields):
                fields = []
            for kind, entries in (("signal", signals), ("asset", assets), ("model_field",fields),("model_result",consents)):
                # UUIDs need not be unique across kinds. Only a marker on this exact entry counts.
                ids = {UUID(str(entry["origin_id"])) for entry in entries if entry.get("external_export") is not None}
                if ids:
                    approved[kind] = ids
    digest = "deny"
    if approved:
        material = [str(current["id"]), current["key_version"], fence,
                    {k: sorted(map(str, v)) for k, v in approved.items()}]
        if fields:
            material.append(sorted(fields,key=lambda f:f["origin_id"]))
        if consents:
            material.append(sorted(consents,key=lambda c:c["origin_id"]))
        digest = canonical_hash(material)
    previous = await fetch_one(session, """
        SELECT external_export_snapshot_revision AS revision, external_export_snapshot_digest AS digest
          FROM replica_catalog_state WHERE tenant_id=:tenant AND origin_installation_id=:origin FOR UPDATE
    """, params)
    if previous and previous["revision"] is not None:
        if previous["revision"] > revision:
            return
        if previous["revision"] == revision and previous["digest"] != digest:
            # Inconsistent equal-revision or old-version snapshot: fail closed until a newer revision.
            digest, approved = "deny", {}
    await execute(session, """
        DELETE FROM replica_external_export_grants
         WHERE tenant_id=:tenant AND origin_installation_id=:origin AND origin_tenant_id=:otid AND source_kind IN ('signal','asset','model_field','model_result')
    """, params)
    await execute(session,"""DELETE FROM replica_model_result_consents c USING peer_trust t
         WHERE c.tenant_id=:tenant AND c.peer_trust_id=t.id AND t.tenant_id=c.tenant_id
           AND t.peer_installation_id=:origin AND t.peer_tenant_id=:otid""",params)
    for kind, ids in approved.items():
        if kind == "model_result":
            from .model_result_consent import install

            await install(session,{**params,"trust":current["id"],"kv":current["key_version"],
                                   "epoch":fence[0],"policy":fence[1]},consents)
            continue
        if kind == "model_field":
            from .model_export import install_fields

            await install_fields(session,{**params,"trust":current["id"],"kv":current["key_version"],
                                          "epoch":fence[0],"policy":fence[1],"snapshot":revision},fields)
            continue
        projection, mapped_kind = ("replica_signals", "signal") if kind == "signal" else ("replica_resources", "resource")
        # Persist bounded original intent only for a real mapped active signal. Visibility separately
        # requires matching epoch, source capability, current policy, heartbeat and application grant.
        await execute(session, f"""
            INSERT INTO replica_external_export_grants (tenant_id,peer_trust_id,origin_installation_id,origin_tenant_id,
                origin_epoch,source_kind,source_id,policy_revision,allow_external_export,peer_key_version)
            SELECT m.tenant_id,:trust,m.origin_installation_id,m.origin_tenant_id,:epoch,:kind,m.origin_id,:policy,true,:kv
              FROM replica_identity_map m JOIN {projection} s ON s.tenant_id=m.tenant_id AND s.center_id=m.center_id
               AND s.origin_installation_id=m.origin_installation_id AND s.origin_id=m.origin_id
             WHERE m.tenant_id=:tenant AND m.origin_installation_id=:origin AND m.origin_tenant_id=:otid
               AND m.kind=:mapped_kind AND m.origin_id=ANY(CAST(:ids AS uuid[])) AND s.accessible AND s.status='ACTIVE'
        """, {**params, "ids": list(ids), "kind": kind, "mapped_kind": mapped_kind, "trust": current["id"], "kv": current["key_version"],
              "epoch": fence[0], "policy": fence[1]})
    await execute(session, """
        UPDATE replica_catalog_state SET external_export_snapshot_digest=:digest,external_export_snapshot_revision=:rev
         WHERE tenant_id=:tenant AND origin_installation_id=:origin AND origin_tenant_id=:otid
    """, {**params, "digest": digest, "rev": revision})


async def owner_export_proof(session, tenant, origin, trust):
    """One indexed metadata lookup per heartbeat. Recovery requires the current owner's generation."""
    if (trust.get("state") != "ACTIVE" or any(trust.get(k) for k in
            ("security_suspended", "local_paused", "center_paused", "sync_paused"))):
        return None
    row = await fetch_one(session, """
        SELECT COALESCE((SELECT current_revision FROM replica_catalog_revision WHERE tenant_id=:tenant),0) AS revision,
               COALESCE((SELECT active_epoch FROM telemetry_generations WHERE tenant_id=:tenant),1) AS epoch,
               COALESCE((SELECT revision FROM sync_policies WHERE tenant_id=:tenant AND origin_installation_id=:origin),1)
                  AS policy_revision
    """, {"tenant": tenant, "origin": origin})
    if not row:
        return None
    return {**row, "version": 1, "scope_revision": int((trust.get("export_scope_json") or {}).get("scope_revision") or 1)}


def received_export_proof(metadata, peer):
    proof = metadata.get("external_export") if isinstance(metadata, dict) else None
    if (not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1
            or type(proof.get("revision")) is not int or not 0 <= proof["revision"] <= 2**63-1
            or any(type(proof.get(k)) is not int or not 1 <= proof[k] <= 2**63-1
                   for k in ("epoch", "policy_revision", "scope_revision"))
            or not peer.get("peer_trust_id") or type(peer.get("key_version")) is not int):
        return None
    return {**{k: proof[k] for k in ("version","revision","epoch","policy_revision","scope_revision")},
            "trust_id": str(peer["peer_trust_id"]), "key_version": peer["key_version"]}
