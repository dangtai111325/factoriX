"""Read-only viewer for mirrored Edge dashboards (``replica_dashboards``).

Remote dashboards are published on an Edge installation and mirrored into Center as a read-only
snapshot. Center never edits, publishes or silently "syncs" them: the list/detail endpoints only read
the mirrored row and its published document. When the mirrored document is missing or cannot be
validated by this Center version, the API returns an explicit ``metadata_only`` result with a reason
instead of fabricating an empty/local copy.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.dashboards.documents import validate_structure, upgrade_document
from factorix.modules.common import fetch_all, iso_ms, utcnow
from factorix.platform.errors import AppError

HEARTBEAT_OFFLINE_AFTER_S = 20

_TERMINAL_LINK_STATES = {"REVOKED", "AUTH_ERROR", "INCOMPATIBLE", "PAIRING", "UNPAIRED"}

_READ_ONLY_PERMISSIONS = {
    "read": True,
    "edit": False,
    "publish": False,
    "delete": False,
    "export": False,
    "duplicate": False,
    "mode": "read_only",
}



def _json(raw: Any) -> Any:
    if isinstance(raw, (str, bytes)):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def effective_link_status(row: dict[str, Any], *, now: datetime | None = None) -> str:
    """Effective Edge link status using the same 20 s heartbeat rule as fleet service/adapters."""
    status = str(row.get("link_status") or "OFFLINE").upper()
    if status in _TERMINAL_LINK_STATES:
        return status
    if "last_seen_at" in row:
        last_seen = row.get("last_seen_at")
        if last_seen is None:
            return "OFFLINE"
        if isinstance(last_seen, str):
            try:
                last_seen = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
            except ValueError:
                last_seen = None
        if isinstance(last_seen, datetime):
            if last_seen.tzinfo is None and (now or utcnow()).tzinfo is not None:
                last_seen = last_seen.replace(tzinfo=(now or utcnow()).tzinfo)
            if (now or utcnow()) - last_seen > timedelta(seconds=HEARTBEAT_OFFLINE_AFTER_S):
                return "OFFLINE"
    return status


def remote_provenance(row: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    origin_id = str(row["origin_installation_id"]) if row.get("origin_installation_id") else None
    origin_label = str(row.get("origin_label") or row.get("edge_label") or "") or origin_id
    return {
        "owner_kind": "EDGE_MIRROR",
        "origin_installation_id": origin_id,
        "origin_label": origin_label,
        "fleet_installation_id": str(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
        "link_status": effective_link_status(row, now=now),
        "read_only": True,
        "sync_mode": "mirrored_published_revision",
        "note": (
            "Read-only mirror of a dashboard published on an Edge installation. "
            "Center does not hold an editable local copy; changes are made on the Edge and republished."
        ),
    }


def rewrite_uuid_refs(node: Any, id_map: dict[str, str]) -> Any:
    """Rewrite Edge-origin UUID references to their mapped Center UUIDs (same as Edge->Center duplicate)."""
    if not id_map:
        return node
    if isinstance(node, dict):
        return {k: v if node.get("kind") == "model_field" and k in {"point_id", "field_id"}
                else rewrite_uuid_refs(v, id_map) for k, v in node.items()}
    if isinstance(node, list):
        return [rewrite_uuid_refs(v, id_map) for v in node]
    if isinstance(node, str):
        low = node.strip().lower()
        return id_map.get(low, node)
    return node


def analyze_remote_document(raw: Any, id_map: dict[str, str] | None = None) -> dict[str, Any]:
    """Classify a mirrored Edge dashboard document as viewable (read-only) or metadata-only.

    never fabricates a document: invalid/empty documents yield ``metadata_only=True`` with a reason.
    """
    parsed = _json(raw)
    if not isinstance(parsed, dict) or not parsed:
        return {
            "document": None,
            "metadata_only": True,
            "capability": "metadata_only",
            "capability_reason": "DOCUMENT_UNAVAILABLE",
            "capability_message": "The mirrored Edge dashboard has no published document on Center yet.",
            "issues": [],
            "upgrade_notes": [],
        }
    rewritten = rewrite_uuid_refs(parsed, id_map or {})
    doc, issues = validate_structure(rewritten)
    if doc is not None:
        notes = [i["message"] for i in issues if i.get("code") == "LEGACY_UPGRADED"]
        return {
            "document": doc,
            "metadata_only": False,
            "capability": "read_only_viewer",
            "capability_reason": None,
            "capability_message": None,
            "issues": issues,
            "upgrade_notes": notes,
        }
    upgraded, upgrade_notes = upgrade_document(rewritten)
    if isinstance(upgraded, dict):
        doc2, issues2 = validate_structure(upgraded)
        if doc2 is not None:
            return {
                "document": doc2,
                "metadata_only": False,
                "capability": "read_only_viewer",
                "capability_reason": None,
                "capability_message": None,
                "issues": issues2,
                "upgrade_notes": list(upgrade_notes or []),
            }
    errors = [i for i in issues if i.get("severity") == "error"] or issues
    return {
        "document": None,
        "metadata_only": True,
        "capability": "metadata_only",
        "capability_reason": "DOCUMENT_UNSUPPORTED",
        "capability_message": (
            "This Edge dashboard document cannot be rendered by this Center version; "
            "only its mirrored metadata is shown."
        ),
        "issues": errors,
        "upgrade_notes": list(upgrade_notes or []),
    }


def _widget_count(document: dict[str, Any] | None) -> int | None:
    if not isinstance(document, dict):
        return None
    widgets = document.get("widgets")
    return len(widgets) if isinstance(widgets, list) else 0


def remote_dashboard_item(row: dict[str, Any], *, now: datetime | None = None,
                          analysis: dict[str, Any] | None = None) -> dict[str, Any]:
    """Public list/detail metadata of a remote dashboard (strictly read-only)."""
    analysis = analysis if analysis is not None else analyze_remote_document(row.get("document_json"))
    origin_id = str(row["origin_installation_id"]) if row.get("origin_installation_id") else None
    origin_label = str(row.get("origin_label") or row.get("edge_label") or "") or origin_id
    revision = int(row.get("published_revision") or 0)
    return {
        "id": str(row["center_id"]),
        "remote": True,
        "read_only": True,
        "metadata_only": bool(analysis["metadata_only"]),
        "capability": analysis["capability"],
        "capability_reason": analysis["capability_reason"],
        "capability_message": analysis["capability_message"],
        "name": str(row.get("name") or "Dashboard"),
        "description": str(row.get("description") or ""),
        "status": "PUBLISHED",
        "published_revision": revision,
        "revision": revision,
        "published_at": iso_ms(row.get("updated_at")),
        "updated_at": iso_ms(row.get("updated_at")),
        "widget_count": _widget_count(analysis.get("document")),
        "origin_id": str(row["origin_id"]) if row.get("origin_id") else None,
        "origin_installation_id": origin_id,
        "origin_label": origin_label,
        "edge_label": origin_label,
        "fleet_installation_id": str(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
        "link_status": effective_link_status(row, now=now),
        "last_seen_at": iso_ms(row.get("last_seen_at")),
        "permissions": dict(_READ_ONLY_PERMISSIONS),
        "provenance": remote_provenance(row, now=now),
    }


async def list_remote_dashboards(session: AsyncSession, tenant_id: UUID, *, q: str | None = None) -> dict[str, Any]:
    """Mirrored Edge dashboards visible to this tenant (read-only metadata list)."""
    rows = await fetch_all(
        session,
        """
        SELECT rd.center_id, rd.origin_id, rd.origin_installation_id, rd.name, rd.description,
               rd.published_revision, rd.document_json, rd.updated_at,
               fi.id AS fleet_installation_id, fi.label AS origin_label,
               fi.link_status, fi.last_seen_at
        FROM replica_dashboards rd
        JOIN fleet_installations fi
          ON fi.tenant_id = rd.tenant_id AND fi.origin_installation_id = rd.origin_installation_id
        WHERE rd.tenant_id = :tenant_id
          AND rd.accessible = TRUE
          AND fi.enrollment_state = 'CONFIRMED'
          AND rd.published_revision > 0
        ORDER BY fi.label, rd.name
        """,
        {"tenant_id": tenant_id},
    )
    now = utcnow()
    needle = (q or "").strip().lower()
    items: list[dict[str, Any]] = []
    for row in rows:
        if needle and needle not in " ".join(
            str(row.get(k) or "") for k in ("name", "description", "origin_label")
        ).lower():
            continue
        items.append(remote_dashboard_item(row, now=now))
    items.sort(key=lambda i: (str(i["origin_label"] or "").lower(), str(i["name"]).lower(), str(i["id"])))
    return {"items": items, "total": len(items), "observed_at": iso_ms(now)}


def scoped_remote_analysis(raw: Any, id_map: dict[str, str]) -> dict[str, Any]:
    """Never allow an origin UUID or dynamic selector to resolve against local sources."""
    analysis = analyze_remote_document(raw)
    doc = analysis.get("document")
    if doc is None:
        return analysis

    def check(node: Any) -> bool:
        if isinstance(node, list):
            return all(check(value) for value in node)
        if not isinstance(node, dict):
            return True
        if node.get("kind") in {"signal_key", "role"}:
            return False
        for key in ("signal_id", "model_id", "resource_id", "site_id"):
            if node.get(key) is not None and str(node[key]).lower() not in id_map:
                return False
        return all(check(value) for value in node.values())

    if doc.get("variables") or not check(doc):
        return {
            **analysis,
            "document": None,
            "metadata_only": True,
            "capability": "metadata_only",
            "capability_reason": "ORIGIN_BINDINGS_UNAVAILABLE",
            "capability_message": "One or more source references cannot be safely resolved within this Edge origin. Open the origin Edge to view the published dashboard.",
        }
    return analyze_remote_document(doc, id_map)


async def get_remote_dashboard(session: AsyncSession, tenant_id: UUID, dashboard_id: UUID) -> dict[str, Any]:
    """One mirrored Edge dashboard: read-only document viewer or honest metadata-only fallback."""
    rows = await fetch_all(
        session,
        """
        SELECT rd.center_id, rd.origin_id, rd.origin_installation_id, rd.name, rd.description,
               rd.published_revision, rd.document_json, rd.updated_at,
               fi.id AS fleet_installation_id, fi.label AS origin_label,
               fi.link_status, fi.last_seen_at, fi.enrollment_state, fi.origin_tenant_id
        FROM replica_dashboards rd
        JOIN fleet_installations fi
          ON fi.tenant_id = rd.tenant_id AND fi.origin_installation_id = rd.origin_installation_id
        WHERE rd.tenant_id = :tenant_id
          AND rd.center_id = :dashboard_id
          AND rd.accessible = TRUE
          AND fi.enrollment_state = 'CONFIRMED'
          AND rd.published_revision > 0
        """,
        {"tenant_id": tenant_id, "dashboard_id": dashboard_id},
    )
    row = rows[0] if rows else None
    if row is None or str(row.get("enrollment_state") or "").upper() != "CONFIRMED":
        raise AppError(404, "NOT_FOUND", "Remote dashboard not found.")
    now = utcnow()
    id_map: dict[str, str] = {}
    origin_oid = row.get("origin_installation_id")
    if origin_oid is not None:
        try:
            oiid = origin_oid if isinstance(origin_oid, UUID) else UUID(str(origin_oid))
        except ValueError:
            oiid = None
        if oiid is not None:
            map_rows = await fetch_all(
                session,
                """
                SELECT m.origin_id, m.center_id FROM replica_identity_map m
                WHERE m.tenant_id = :tenant_id AND m.origin_installation_id = :oiid AND m.origin_tenant_id = :otid
                  AND EXISTS (
                    SELECT 1 FROM replica_signals r WHERE m.kind = 'signal' AND r.center_id = m.center_id
                      AND r.tenant_id = m.tenant_id AND r.origin_installation_id = m.origin_installation_id AND r.accessible AND r.status = 'ACTIVE'
                    UNION ALL
                    SELECT 1 FROM replica_models r WHERE m.kind = 'model' AND r.center_id = m.center_id
                      AND r.tenant_id = m.tenant_id AND r.origin_installation_id = m.origin_installation_id AND r.accessible AND r.status = 'ACTIVE'
                    UNION ALL
                    SELECT 1 FROM replica_resources r WHERE m.kind = 'resource' AND r.center_id = m.center_id
                      AND r.tenant_id = m.tenant_id AND r.origin_installation_id = m.origin_installation_id AND r.accessible AND r.status = 'ACTIVE'
                  )
                """,
                {"tenant_id": tenant_id, "oiid": oiid, "otid": row["origin_tenant_id"]},
            )
            id_map = {str(m["origin_id"]).lower(): str(m["center_id"]).lower() for m in map_rows if m.get("origin_id")}
    analysis = scoped_remote_analysis(row.get("document_json"), id_map)
    item = remote_dashboard_item(row, now=now, analysis=analysis)
    return {
        **item,
        "document": analysis["document"],
        "issues": analysis["issues"],
        "upgrade_notes": analysis["upgrade_notes"],
    }
