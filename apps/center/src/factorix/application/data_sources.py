"""Bounded operator source lookup. Replica scopes are checked on every lookup and re-resolution."""

from __future__ import annotations

import re
import unicodedata
from uuid import UUID

from factorix.application.replication.read_access import replica_grants
from factorix.modules.common import fetch_all
from factorix.modules.model_field_units import LOCAL_FIELD_UNIT

# Use the same Vietnamese transliteration in the indexed candidate query and in the browser.
_ACCENTS = "àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ"
_ASCII = "".join(unicodedata.normalize("NFD", c)[0] if c != "đ" else "d" for c in _ACCENTS)
_SOURCES = """
WITH RECURSIVE asset AS (
    SELECT id,parent_id,name,CAST(:node AS uuid) AS origin FROM resources WHERE tenant_id=:tenant AND status='ACTIVE' AND archived_at IS NULL
    UNION ALL SELECT center_id,mapped_parent_id,name,origin_installation_id FROM replica_resources
        WHERE tenant_id=:tenant AND status='ACTIVE' AND accessible
), tree AS (
    SELECT id,origin,ARRAY[id] AS ids,ARRAY[name::text] AS path FROM asset WHERE parent_id IS NULL
    UNION ALL SELECT a.id,a.origin,t.ids || a.id,t.path || a.name::text FROM asset a JOIN tree t ON t.id=a.parent_id AND a.origin=t.origin
      WHERE NOT a.id=ANY(t.ids)
), sources AS (
    SELECT s.id AS point_id,'signal'::text AS kind,s.id AS source_id,CAST(:node AS uuid) AS origin_id,
           false AS replica,s.resource_id,s.display_name AS label,s.key,s.data_type,s.unit,s.version AS revision,
           NULL::uuid AS field_id,NULL::text AS field_path
      FROM signal_definitions s WHERE s.tenant_id=:tenant AND s.status='ACTIVE'
    UNION ALL
    SELECT s.center_id,'signal',s.origin_id,s.origin_installation_id,true,s.mapped_resource_id,s.display_name,s.key,
           s.data_type,s.unit,s.version,NULL,NULL
      FROM replica_signals s WHERE s.tenant_id=:tenant AND s.status='ACTIVE' AND s.accessible
    UNION ALL
    SELECT i.point_id,'model_field',g.id,CAST(:node AS uuid),false,g.resource_id,g.display_name || ' · ' || i.field_path,
           i.field_path,i.data_type,""" + LOCAL_FIELD_UNIT + """ AS unit,g.version,i.field_id,i.field_path
      FROM integration_model_fields i JOIN output_groups g ON i.model_id=g.id AND i.tenant_id=g.tenant_id
     WHERE i.tenant_id=:tenant AND NOT i.replica AND i.active AND g.status='ACTIVE' AND i.schema_revision=g.version
    UNION ALL
    SELECT i.point_id,'model_field',m.origin_id,m.origin_installation_id,true,m.mapped_resource_id,m.name || ' · ' || i.field_path,
           i.field_path,i.data_type,i.unit,m.revision,i.field_id,i.field_path
      FROM integration_model_fields i JOIN replica_models m ON m.center_id=i.model_id AND m.tenant_id=i.tenant_id
     WHERE i.tenant_id=:tenant AND i.replica AND i.active AND m.accessible AND m.status IN ('RUNNING','PAUSED','ACTIVE')
       AND i.schema_revision=m.revision
)
SELECT s.*,COALESCE(t.path,ARRAY[]::text[]) AS asset_path,
       CASE WHEN s.kind='model_field' THEN i.model_id END AS model_id,
       connection.protocol,
       CASE WHEN NOT s.replica THEN NULL
            WHEN f.link_status='ONLINE' AND (f.last_seen_at IS NULL OR f.last_seen_at<now()-interval '20 seconds') THEN 'STALE'
            ELSE f.link_status END AS link_status,
       CASE WHEN s.replica THEN f.label ELSE CAST(:node_label AS text) END AS origin_label
  FROM sources s LEFT JOIN tree t ON t.id=s.resource_id AND t.origin=s.origin_id
  LEFT JOIN integration_model_fields i ON i.tenant_id=:tenant AND i.point_id=s.point_id AND s.kind='model_field'
  LEFT JOIN LATERAL (SELECT c.protocol FROM signal_bindings b JOIN source_fields sf ON sf.id=b.source_field_id
      JOIN acquisition_jobs j ON j.id=sf.acquisition_job_id JOIN connections c ON c.id=j.connection_id AND c.tenant_id=:tenant
      WHERE b.signal_id=s.point_id AND s.kind='signal' AND NOT s.replica AND b.enabled AND b.valid_from<=now()
        AND (b.valid_to IS NULL OR b.valid_to>now()) AND c.status='ACTIVE'
      ORDER BY b.valid_from DESC,b.id LIMIT 1) connection ON true
  LEFT JOIN fleet_installations f ON s.replica AND f.tenant_id=:tenant AND f.origin_installation_id=s.origin_id
     AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
 WHERE (s.resource_id IS NULL OR t.id IS NOT NULL) AND (NOT s.replica OR f.id IS NOT NULL)
   AND (CAST(:after AS uuid) IS NULL OR s.point_id>:after) AND (CAST(:ids AS uuid[]) IS NULL OR s.point_id=ANY(CAST(:ids AS uuid[])))
   AND (CAST(:protocol AS text) IS NULL OR lower(connection.protocol)=lower(:protocol))
   AND (CAST(:model AS uuid) IS NULL OR i.model_id=:model) AND (CAST(:path AS text) IS NULL OR s.field_path=:path)
   AND (CAST(:origin AS uuid) IS NULL OR s.origin_id=:origin) AND (CAST(:asset AS uuid) IS NULL OR :asset=ANY(t.ids))
   AND (CAST(:kind AS text) IS NULL OR kind=:kind) AND (CAST(:dtype AS text) IS NULL OR s.data_type=:dtype)
   AND NOT EXISTS (SELECT FROM unnest(CAST(:terms AS text[])) term
       WHERE strpos(translate(lower(concat_ws(' ',array_to_string(t.path,' '),s.label,s.key,CASE WHEN s.replica THEN f.label ELSE CAST(:node_label AS text) END)),:accents,:ascii),term)=0)
 ORDER BY s.point_id LIMIT :limit
"""


async def source_page(
    session,
    tenant,
    node,
    *,
    node_label,
    q="",
    kind=None,
    origin=None,
    asset=None,
    dtype=None,
    protocol=None,
    model=None,
    path=None,
    after=None,
    ids=None,
    limit=50,
):
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    # Peers can share a machine code but use "EQ 7", "EQ-7" or "EQ_7"
    # in display paths. Normalize search only. Keep IDs and labels intact.
    normalized = re.sub(r"[ _–—-]+", " ", q.lower()).strip()
    terms = [unicodedata.normalize("NFD", t).replace("đ", "d") for t in re.findall(r"[^\W\d_]+ \d+\b|\S+", normalized)]
    args = dict(
        tenant=tenant,
        node=node,
        node_label=node_label,
        terms=["".join(c for c in term if not unicodedata.combining(c)) for term in terms],
        kind=kind,
        origin=origin,
        asset=asset,
        dtype=dtype,
        protocol=protocol,
        model=model,
        path=path,
        ids=ids,
        accents=_ACCENTS + "-_–—",
        ascii=_ASCII + "    ",
    )
    visible = []
    while len(visible) <= limit:
        rows = await fetch_all(session, _SOURCES, {**args, "after": after, "limit": max(limit + 1, 64)})
        if not rows:
            break
        lookup_ids = [r["model_id"] or r["point_id"] for r in rows]
        grants = await replica_grants(session, tenant, lookup_ids)
        for row, lookup in zip(rows, lookup_ids):
            grant = grants.get(lookup)
            if row["replica"]:
                if not grant or grant.origin != row["origin_id"] or not grant.allows(row["field_path"]):
                    continue
            elif lookup in grants:
                continue
            visible.append(row)
            if len(visible) > limit:
                break
        after = rows[-1]["point_id"]
        if len(rows) < max(limit + 1, 64):
            break
    return {"items": visible[:limit], "next_cursor": visible[limit - 1]["point_id"] if len(visible) > limit else None}


async def describe(session, tenant, items):
    from factorix.application.dashboards.sources import resolve_sources

    if not items:
        return []
    refs = [
        (
            {"kind": "signal", "signal_id": str(r["point_id"])}
            if r["kind"] == "signal"
            else {"kind": "model_field", "model_id": str(r["model_id"]), "field_path": r["field_path"]}
        )
        for r in items
    ]
    result = await resolve_sources(session, tenant, {}, refs)
    return [
        dict(r, reference=ref, capabilities=meta["capabilities"])
        for r, ref, meta in zip(items, refs, result)
        if meta.get("ok")
    ]


async def inspect_source(session, tenant, node, point, *, node_label, permissions):
    from factorix.application.data_api.model_contracts import _body
    from factorix.application.live.latest_api import latest_states
    from factorix.application.model_evidence import display_expression, explain_coalesce, recent_decisions
    from factorix.domain.body import iter_fields, pointer, spec_refs
    from factorix.modules.common import fetch_one
    from factorix.modules.storage_bindings import extract_field
    from factorix.platform.errors import AppError
    from factorix.platform.permissions import METADATA_READ

    page = await source_page(session, tenant, node, node_label=node_label, ids=[point], limit=1)
    items = await describe(session, tenant, page["items"])
    if not items:
        raise AppError(404, "SOURCE_UNAVAILABLE", "Source is unavailable.")
    row = items[0]
    result = {"source": row, "latest": None, "calculation": None}
    if row["kind"] == "signal" and METADATA_READ in permissions:
        current = await latest_states(session, tenant, [point])
        if current:
            keys = (
                "value_json",
                "quality",
                "freshness",
                "reason_code",
                "source_time",
                "received_time",
                "event_time",
                "last_acquired_at",
                "last_value_changed_at",
                "expected_interval_ms",
            )
            result["latest"] = {
                k: current[0].get(k) for k in (*keys, "delivery_lag_ms", "connection_health", "stale_after_ms")
            }
            latest = current[0].get("value", current[0].get("value_json"))
            result["latest"]["value_json"] = (
                latest.get("v") if isinstance(latest, dict) and set(latest) == {"v"} else latest
            )
    if row["kind"] == "model_field" and row["replica"]:
        remote = (await preview_readings(session, tenant, [row], installation=node)).get(point)
        if remote:
            result["latest"] = {
                "value_json": remote.get("value"),
                "quality": remote["quality"],
                "freshness": remote["freshness"],
                "event_time": remote.get("evaluated_at"),
                "reason_code": remote.get("reason"),
            }
            result["calculation"] = {
                "evidence": "OUTPUT_ONLY" if remote.get("evaluation_id") else "UNVERIFIED_REPLICA",
                "evaluation_id": remote.get("evaluation_id"),
                "evaluated_at": remote.get("evaluated_at"),
            }
    if row["kind"] == "model_field" and not row["replica"]:
        model = await fetch_one(
            session,
            """
            SELECT g.spec_json,g.state,g.version,g.sample_ms,m.sampled_at,m.evaluation_id,m.body_text,m.field_outcomes,
                m.evaluation_epoch,m.schema_revision,COALESCE(e.active_epoch,1) AS epoch
            FROM output_groups g LEFT JOIN model_state m ON m.group_id=g.id AND m.tenant_id=g.tenant_id
            LEFT JOIN telemetry_generations e ON e.tenant_id=g.tenant_id WHERE g.tenant_id=:tenant AND g.id=:model
                AND g.status='ACTIVE' AND g.version=:revision""",
            dict(tenant=tenant, model=row["model_id"], revision=row["revision"]),
        )
        if not model:
            raise AppError(409, "SOURCE_CHANGED", "Reload the source after its model changed.")
        spec = _body(model["spec_json"])
        field = next(
            (f for path, f in iter_fields(spec) if pointer(path).lstrip("/") == row["field_path"].lstrip("/")), {}
        )
        dependencies, resources = spec_refs(
            {"root": {"type": "object", "children": [field]}, "strict": spec.get("strict")}
        )
        requested = [UUID(s) for s in sorted(dependencies)]
        # Expressions may contain real source identifiers. Hide the expression when any of its
        # signal or resource references cannot be proved visible in this operator context.
        seen = {}
        for start in range(0, len(requested), 200):
            batch = requested[start : start + 200]
            matches = await source_page(session, tenant, node, node_label=node_label, ids=batch, limit=len(batch))
            for source in matches["items"]:
                seen[str(source["point_id"])] = source
        expression = field.get("expr") if set(seen) == dependencies and not resources else None
        calculation = {
            "mode": field.get("mode"),
            "expression": expression,
            "strict_mode": (spec.get("strict") or {}).get("mode"),
            "evidence": "NO_EVALUATION",
            "evaluation_id": None,
        }
        if (
            METADATA_READ in permissions
            and model["evaluation_id"]
            and model["evaluation_epoch"] == model["epoch"]
            and model["schema_revision"] == row["revision"]
        ):
            found, value = extract_field(_body(model["body_text"]), row["field_path"])
            outcome = (model["field_outcomes"] or {}).get(row["field_path"]) or {}
            calculation.update(
                evidence="OUTPUT_ONLY",
                evaluation_id=model["evaluation_id"],
                evaluated_at=model["sampled_at"],
                schema_revision=model["schema_revision"],
            )
            explanation = strict_explanation(
                spec.get("strict"), row["field_path"], _body(model["body_text"]), model["field_outcomes"] or {}, seen
            )
            if explanation:
                calculation.update(explanation)
            elif expression and not resources and set(seen) == dependencies:
                calculation["display_expression"] = display_expression(expression, seen)
                decisions = explain_coalesce(outcome, seen, dependencies, node=node)
                if decisions:
                    calculation.update(decisions)
                recent = await recent_decisions(session, tenant, node, row, model, seen, dependencies)
                if recent:
                    calculation["recent"] = recent
            local_assets = {r["resource_id"] for r in seen.values() if not r.get("replica") and r.get("resource_id")}
            if local_assets and set(seen) == dependencies and all(
                not r.get("replica") and r.get("resource_id") for r in seen.values()
            ):
                # A Center expression can span several factories. Only name one
                # site timezone when it is known for every local input.
                zone = await fetch_one(
                    session,
                    """SELECT MIN(s.timezone) AS timezone
                       FROM resources r JOIN sites s ON s.id=r.site_id AND s.tenant_id=r.tenant_id
                       WHERE r.tenant_id=:tenant AND r.id=ANY(CAST(:assets AS uuid[])) AND r.status='ACTIVE'
                       HAVING COUNT(s.timezone)=:n AND COUNT(DISTINCT s.timezone)=1""",
                    {"tenant": tenant, "assets": list(local_assets), "n": len(local_assets)},
                )
                if zone and zone.get("timezone"):
                    calculation["site_timezone"] = zone["timezone"]
            from factorix.domain.signal_state import canonical_stale_after_ms
            from datetime import UTC, datetime

            age = (datetime.now(UTC) - model["sampled_at"]).total_seconds() * 1000
            fresh = model["state"] == "RUNNING" and 0 <= age <= canonical_stale_after_ms(model["sample_ms"])
            result["latest"] = {
                "freshness": "FRESH" if fresh else "STALE",
                "value_json": value if found and outcome.get("quality") == "GOOD" else None,
                "quality": outcome.get("quality"),
                "source_time": outcome.get("source_time"),
                "reason_code": outcome.get("reason"),
                "event_time": model["sampled_at"],
            }
        result["calculation"] = calculation
    return result


def strict_explanation(strict, field_path, body, outcomes, visible):
    """Use only values captured by the evaluator, with exact currently authorized origin identities."""
    if field_path not in {"total_production_rate", "total_power", "specific_energy_rate"}:
        return None
    if not strict or strict.get("mode") != "multi_edge_summary" or not isinstance(body.get("inputs"), list):
        return None
    status = {item.get("key"): item for item in body["inputs"] if isinstance(item, dict)}
    values = []
    for factory in strict.get("factories", []):
        for role in ("production_rate", "power"):
            source = visible.get(str(factory.get(role + "_signal_id")))
            if not source or str(source["origin_id"]) != str(factory.get("origin_installation_id")):
                return None
            key = str(factory["key"]) + "_" + role
            item = status.get(key)
            if not item or key not in body:
                return None
            proof = outcomes.get(key) or {}
            values.append(
                {
                    "role": role,
                    "point_id": source["point_id"],
                    "label": source["label"],
                    "origin_label": source["origin_label"],
                    "value": body[key] if item.get("valid") else None,
                    "quality": proof.get("quality"),
                    "source_time": proof.get("source_time"),
                    "unit": source["unit"],
                    "valid": bool(item.get("valid")),
                    "reason": item.get("reason"),
                }
            )
    if not values:
        return None
    formulas = {
        "total_power": "sum(power)",
        "total_production_rate": "sum(production_rate)",
        "specific_energy_rate": "sum(power) / sum(production_rate)",
    }
    expression = None
    result = body.get(field_path)
    if type(result) in (int, float) and all(i["valid"] and type(i["value"]) in (int, float) for i in values):

        def terms(role):
            return " + ".join(str(i["value"]) for i in values if i["role"] == role)

        lhs = {
            "total_power": terms("power"),
            "total_production_rate": terms("production_rate"),
            "specific_energy_rate": f"({terms('power')}) / ({terms('production_rate')})",
        }[field_path]
        expression = f"{lhs} = {result}"
    return {
        "evidence": "COMMITTED_INPUTS",
        "inputs": values,
        "coverage": body.get("coverage"),
        "expression": formulas[field_path],
        "substituted": expression,
    }


async def preview_readings(session, tenant, items, installation=None):
    """Read only this candidate page, independent of how many sources the installation operates."""
    from datetime import UTC, datetime
    from factorix.application.data_api.model_contracts import _body
    from factorix.application.live.latest_api import latest_states
    from factorix.domain.signal_state import canonical_stale_after_ms
    from factorix.modules.storage_bindings import extract_field

    signals = [r["point_id"] for r in items if r["kind"] == "signal"]
    values = {}
    for start in range(0, len(signals), 200):
        for r in await latest_states(session, tenant, signals[start : start + 200]):
            raw = r.get("value", r.get("value_json"))
            value = raw.get("v") if isinstance(raw, dict) and set(raw) == {"v"} else raw
            values[UUID(str(r["signal_id"]))] = dict(
                value=value,
                quality=r.get("quality"),
                freshness=r.get("freshness"),
                source_time=r.get("source_time"),
                acquired_at=r.get("last_acquired_at"),
                reason=r.get("reason_code"),
            )
    fields = [r["point_id"] for r in items if r["kind"] == "model_field" and not r["replica"]]
    if fields:
        rows = await fetch_all(
            session,
            """SELECT i.point_id,i.field_path,m.body_text,m.sampled_at,m.field_outcomes,
             g.sample_ms,g.state FROM integration_model_fields i JOIN output_groups g ON g.id=i.model_id AND g.tenant_id=i.tenant_id
             JOIN model_state m ON m.group_id=g.id AND m.tenant_id=i.tenant_id AND m.schema_revision=g.version
             LEFT JOIN telemetry_generations t ON t.tenant_id=i.tenant_id WHERE i.tenant_id=:tenant
             AND i.active AND i.schema_revision=g.version AND m.evaluation_id IS NOT NULL AND m.evaluation_epoch=COALESCE(t.active_epoch,1)
             AND i.point_id=ANY(CAST(:ids AS uuid[]))""",
            dict(tenant=tenant, ids=fields),
        )
        now = datetime.now(UTC)
        for r in rows:
            outcome = (r["field_outcomes"] or {}).get(r["field_path"]) or {}
            found, value = extract_field(_body(r["body_text"]), r["field_path"])
            age = (now - r["sampled_at"]).total_seconds() * 1000
            fresh = r["state"] == "RUNNING" and 0 <= age <= canonical_stale_after_ms(r["sample_ms"])
            quality = outcome.get("quality", "UNKNOWN")
            values[r["point_id"]] = dict(
                value=value if found and quality == "GOOD" else None,
                quality=quality,
                freshness="FRESH" if fresh else "STALE",
                source_time=outcome.get("source_time"),
                acquired_at=r["sampled_at"],
                reason=outcome.get("reason"),
            )
    remote = [r for r in items if r["kind"] == "model_field" and r["replica"]]
    if remote:
        from factorix.application.data_api.signal_catalog import CATALOG_TREE
        from factorix.application.fleet.clock import current_error

        for r in remote:
            offline = r.get("link_status") != "ONLINE"
            values[r["point_id"]] = dict(
                value=None,
                quality="UNKNOWN",
                freshness="STALE" if offline else "UNKNOWN",
                reason="ORIGIN_OFFLINE" if offline else "EVALUATION_REVISION_UNVERIFIED",
            )
        if installation:
            rows = await fetch_all(
                session,
                CATALOG_TREE
                + """
                SELECT i.point_id,l.quality,l.sampled_at,l.evaluation_id,l.value_json, x.field_policy,
                    f.health_summary_json->'clock_bound' AS clock_bound
                FROM integration_model_fields i JOIN replica_identity_map im ON im.tenant_id=i.tenant_id
                 AND im.center_id=i.model_id AND im.kind='model'
                JOIN external x ON x.origin_id=im.origin_installation_id AND x.otid=im.origin_tenant_id
                 AND x.source_kind='model_field' AND x.source_id=i.field_id AND x.model_schema_revision=i.schema_revision
                JOIN replica_external_model_latest l ON l.tenant_id=i.tenant_id AND l.point_id=i.point_id
                 AND l.trust_id=x.trust_id AND l.epoch=x.epoch AND l.consent_revision=x.model_consent_revision
                 AND l.schema_revision=i.schema_revision
                JOIN fleet_installations f ON f.tenant_id=i.tenant_id AND f.origin_installation_id=x.origin_id
                 AND f.origin_tenant_id=x.otid AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
                WHERE i.tenant_id=:tenant AND i.replica AND i.active AND i.point_id=ANY(CAST(:points AS uuid[]))""",
                dict(tenant=tenant, installation=installation, points=[r["point_id"] for r in remote]),
            )
            now = datetime.now(UTC)
            for r in rows:
                policy = r["field_policy"] or {}
                age = (now - r["sampled_at"]).total_seconds() * 1000
                bound = current_error(r["clock_bound"], now)
                status = (
                    "UNKNOWN"
                    if bound is None
                    else "FRESH"
                    if (
                        policy.get("state") == "RUNNING"
                        and age >= 0
                        and age + bound <= canonical_stale_after_ms(policy.get("sample_ms"))
                    )
                    else "STALE"
                )
                values[r["point_id"]] = dict(
                    value=(r["value_json"] or {}).get("value") if r["quality"] == "GOOD" else None,
                    quality=r["quality"],
                    freshness=status,
                    evaluation_id=r["evaluation_id"],
                    evaluated_at=r["sampled_at"],
                    reason="CLOCK_UNVERIFIED" if bound is None else None,
                )
    return values
