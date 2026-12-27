"""Field counts and a page of binding evidence for a local acquisition Job."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


# Classify each source field once, even if a binding passed through several revisions.
# A bound field is not a promise that the controller is polling or returning data.
_FIELD_STATE = """
    SELECT f.id AS field_id, j.id AS job_id,
           CASE WHEN bool_or(b.enabled AND b.valid_to IS NULL AND s.status = 'ACTIVE')
                THEN 'ACTIVE'
                WHEN count(b.id) > 0 THEN 'INACTIVE'
                ELSE 'UNBOUND' END AS binding_state
    FROM acquisition_jobs j
    JOIN source_fields f ON f.acquisition_job_id = j.id
    LEFT JOIN signal_bindings b ON b.source_field_id = f.id
    LEFT JOIN signal_definitions s ON s.id = b.signal_id AND s.tenant_id = :tenant_id
    WHERE j.connection_id = :id
"""
_GROUP = " GROUP BY f.id, j.id "
_PAGE_SIZE = 50


async def connection_jobs_with_counts(
    session: AsyncSession, tenant_id: UUID, connection_id: UUID,
) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        "WITH states AS (" + _FIELD_STATE + _GROUP + """
        )
        SELECT j.id, j.name, j.mode, j.interval_ms, j.timeout_ms, j.enabled,
               j.source_config_json, j.config_revision, j.version, count(st.field_id) AS field_count,
               count(*) FILTER (WHERE st.binding_state = 'ACTIVE') AS active_field_count,
               count(*) FILTER (WHERE st.binding_state = 'INACTIVE') AS inactive_field_count,
               count(*) FILTER (WHERE st.binding_state = 'UNBOUND') AS unbound_field_count
        FROM acquisition_jobs j LEFT JOIN states st ON st.job_id = j.id
        WHERE j.connection_id = :id GROUP BY j.id
        ORDER BY (j.name = 'Default Job') DESC, j.name, j.id
        """,
        {"id": connection_id, "tenant_id": tenant_id},
    )


def _label(address: dict[str, Any]) -> str:
    # The inspector needs an address, never arbitrary headers, query values or a request body.
    if address.get("node_id"):
        return str(address["node_id"])
    if address.get("register_area"):
        return f"Unit {address.get('unit_id', 'default')} · {address['register_area']} · offset {address.get('offset', '?')}"
    if address.get("path"):
        path = str(address["path"]).split("?")[0].split("#")[0]
        return f"{address.get('method', 'GET')} {path} · {address.get('jsonpath', '$')}"
    if address.get("topic"):
        return f"{address['topic']} · {address.get('jsonpath', '$')}"
    return " · ".join(
        str(address[key]) for key in (
            "jsonpath", "column", "symbol", "tag", "area", "db_number", "byte_offset", "bit_offset",
            "device_code", "device_number", "memory_area", "word_address", "object_type", "object_instance", "property",
        ) if address.get(key) is not None
    )


async def job_field_page(
    session: AsyncSession, tenant_id: UUID, connection_id: UUID, job_id: UUID,
    binding_state: str, offset: int,
) -> dict[str, Any]:
    if binding_state not in {"ALL", "ACTIVE", "INACTIVE", "UNBOUND"} or offset < 0:
        raise AppError(422, "FIELD_FILTER", "Choose a supported binding state and a nonnegative offset.")
    rows = await fetch_all(
        session,
        "WITH states AS (" + _FIELD_STATE + " AND j.id = :job_id " + _GROUP + """
        )
        SELECT f.id, f.address_kind, f.address_json, f.native_datatype, st.binding_state
        FROM states st JOIN source_fields f ON f.id = st.field_id
        WHERE :state = 'ALL' OR st.binding_state = :state
        ORDER BY f.ordinal, f.id LIMIT :page_size OFFSET :offset
        """,
        {"id": connection_id, "tenant_id": tenant_id, "job_id": job_id, "state": binding_state,
         "page_size": _PAGE_SIZE + 1, "offset": offset},
    )
    for field in rows:
        address = field.pop("address_json", None)
        field["label"] = _label(address)[:240] if isinstance(address, dict) else ""
    return {"items": rows[:_PAGE_SIZE], "has_more": len(rows) > _PAGE_SIZE, "offset": offset, "limit": _PAGE_SIZE}
