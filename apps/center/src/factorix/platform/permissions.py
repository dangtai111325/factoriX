"""Server-side role and permission policy for the FactoriX Center API.

This module is the single source of truth for the fixed minimal role catalog, the permission
catalog, the explicit route/method -> permission map and the object/resource-scope hook points.
The HTTP ``admin`` dependency and the WebSocket ``/stream`` endpoint both call into this module.

The route map is intentionally explicit and default-deny: an authenticated route that is not
listed here is denied for every role (including Administrator) rather than silently falling
back to a legacy allow.  Tests assert that every route depending on ``admin`` is mapped.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from uuid import UUID

from factorix.platform.errors import AppError

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------------------
# Fixed role catalog
# --------------------------------------------------------------------------------------------------

ADMINISTRATOR = "ADMINISTRATOR"
ENGINEER = "ENGINEER"
OPERATOR = "OPERATOR"
VIEWER = "VIEWER"
AUDITOR = "AUDITOR"

ROLE_CATALOG: tuple[str, ...] = (ADMINISTRATOR, ENGINEER, OPERATOR, VIEWER, AUDITOR)
ROLE_DISPLAY_NAMES: dict[str, str] = {
    ADMINISTRATOR: "Administrator",
    ENGINEER: "Engineer",
    OPERATOR: "Operator",
    VIEWER: "Viewer",
    AUDITOR: "Auditor",
}
_ROLE_ALIASES: dict[str, str] = {
    "ADMINISTRATOR": ADMINISTRATOR,
    "ENGINEER": ENGINEER,
    "OPERATOR": OPERATOR,
    "VIEWER": VIEWER,
    "AUDITOR": AUDITOR,
}

#: Explicit legacy 0026 app-only compatibility head.  Only accepted together with the legacy
#: security profile and verify-only schema mode; never inferred or widened.
LEGACY_0026_SCHEMA_HEAD = "0026_archive_retention"


def legacy_0026_compat_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the process is explicitly running app-only against a 0026 schema.

    All three env switches must be explicit (``FACTORIX_SECURITY_PROFILE=legacy`` (or unset,
    whose default is legacy), ``FACTORIX_SCHEMA_MODE=verify`` and
    ``FACTORIX_LEGACY_SCHEMA_HEAD=0026_archive_retention``).  Managed profile or any other head
    fails closed and keeps strict role semantics.
    """
    env = os.environ if environ is None else environ
    raw_profile = env.get("FACTORIX_SECURITY_PROFILE")
    profile = "legacy" if raw_profile is None or not raw_profile.strip() else raw_profile.strip().lower()
    if profile != "legacy":
        return False
    mode = (env.get("FACTORIX_SCHEMA_MODE") or "").strip().lower().replace("_", "-")
    if mode not in {"verify", "verify-only"}:
        return False
    return (env.get("FACTORIX_LEGACY_SCHEMA_HEAD") or "").strip() == LEGACY_0026_SCHEMA_HEAD

# --------------------------------------------------------------------------------------------------
# Permission catalog
# --------------------------------------------------------------------------------------------------

AUTH_SELF = "auth.self"
METADATA_READ = "metadata.read"
HISTORY_READ = "history.read"
HISTORY_WRITE = "history.write"
DASHBOARD_READ = "dashboard.read"
DASHBOARD_WRITE = "dashboard.write"
STORAGE_READ = "storage.read"
STORAGE_WRITE = "storage.write"
MODELS_WRITE = "models.write"
MODELS_OPERATE = "models.operate"
CONFIG_WRITE = "config.write"
CONNECTIONS_OPERATE = "connections.operate"
FLEET_WRITE = "fleet.write"
SYNC_WRITE = "sync.write"
RETENTION_WRITE = "retention.write"
AUDIT_READ = "audit.read"
ADMIN_USERS = "admin.users"
ADMIN_SYSTEM = "admin.system"

PERMISSION_CATALOG: tuple[str, ...] = (
    AUTH_SELF,
    METADATA_READ,
    HISTORY_READ,
    HISTORY_WRITE,
    DASHBOARD_READ,
    DASHBOARD_WRITE,
    STORAGE_READ,
    STORAGE_WRITE,
    MODELS_WRITE,
    MODELS_OPERATE,
    CONFIG_WRITE,
    CONNECTIONS_OPERATE,
    FLEET_WRITE,
    SYNC_WRITE,
    RETENTION_WRITE,
    AUDIT_READ,
    ADMIN_USERS,
    ADMIN_SYSTEM,
)

# Role -> permissions.  Administrator receives the complete catalog; every other role is a
# strict subset.  No wildcard is granted: an unmapped permission is denied even for Administrator.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ADMINISTRATOR: frozenset(PERMISSION_CATALOG),
    ENGINEER: frozenset(
        {
            AUTH_SELF,
            METADATA_READ,
            HISTORY_READ,
            HISTORY_WRITE,
            DASHBOARD_READ,
            DASHBOARD_WRITE,
            STORAGE_READ,
            STORAGE_WRITE,
            MODELS_WRITE,
            MODELS_OPERATE,
            CONFIG_WRITE,
            CONNECTIONS_OPERATE,
        }
    ),
    OPERATOR: frozenset(
        {
            AUTH_SELF,
            METADATA_READ,
            HISTORY_READ,
            DASHBOARD_READ,
            STORAGE_READ,
            MODELS_OPERATE,
            CONNECTIONS_OPERATE,
        }
    ),
    VIEWER: frozenset({AUTH_SELF, METADATA_READ, HISTORY_READ, DASHBOARD_READ, STORAGE_READ}),
    AUDITOR: frozenset({AUTH_SELF, AUDIT_READ}),
}


def normalize_role(value: Any) -> str | None:
    """Return the canonical role name, or None when the value is not in the fixed catalog."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _ROLE_ALIASES.get(text.upper())


def principal_role(row: Mapping[str, Any] | None) -> str | None:
    """Resolve the exact role on a principal row; missing/unknown roles never elevate.

    Legacy schema 0026 synthesis is done explicitly in ``principal_from_token`` only after the
    session row is validated and only when the legacy compatibility switches are active.
    """
    if not row:
        return None
    raw = row.get("role")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    return normalize_role(raw)


def require_role(value: Any) -> str:
    role = normalize_role(value)
    if role is None:
        raise AppError(
            422,
            "INVALID_ROLE",
            "Role must be one of Administrator, Engineer, Operator, Viewer, Auditor.",
        )
    return role


def permissions_for_role(role: str | None) -> list[str]:
    canonical = normalize_role(role)
    if canonical is None:
        return []
    if legacy_0026_compat_enabled():
        if canonical != ADMINISTRATOR:
            return []
        return sorted(ROLE_PERMISSIONS[ADMINISTRATOR] - {ADMIN_USERS})
    return sorted(ROLE_PERMISSIONS.get(canonical, frozenset()))


def has_permission(role: str | None, permission: str | None) -> bool:
    if not permission:
        return False
    canonical = normalize_role(role)
    if canonical is None:
        return False
    if legacy_0026_compat_enabled():
        if canonical != ADMINISTRATOR or permission == ADMIN_USERS:
            return False
        return permission in ROLE_PERMISSIONS[ADMINISTRATOR]
    return permission in ROLE_PERMISSIONS.get(canonical, frozenset())


def has_any_permission(role: str | None, permissions: Iterable[str]) -> bool:
    return any(has_permission(role, item) for item in permissions)


# --------------------------------------------------------------------------------------------------
# Object / resource-scope hooks
# --------------------------------------------------------------------------------------------------

ScopeHook = Callable[[dict[str, Any], str, dict[str, Any]], bool]
_SCOPE_HOOKS: dict[str, list[ScopeHook]] = {}


def register_scope_hook(permission: str, hook: ScopeHook) -> None:
    """Register a hook invoked after the role permission check.

    Hooks receive ``(principal, permission, context)`` where context carries ``route``,
    ``method`` and the route's ``path_params``.  Returning anything other than ``True`` denies
    the request.  Hooks are intentionally out-of-the-box empty so the default object scope is the
    authenticated principal's tenant; callers/tests can add narrower resource policies.
    """
    _SCOPE_HOOKS.setdefault(permission, []).append(hook)


def clear_scope_hooks() -> None:
    _SCOPE_HOOKS.clear()


def enforce_object_scope(
    principal: Mapping[str, Any],
    permission: str,
    *,
    route: str | None = None,
    method: str | None = None,
    path_params: Mapping[str, Any] | None = None,
) -> None:
    hooks = list(_SCOPE_HOOKS.get("*", ())) + list(_SCOPE_HOOKS.get(permission, ()))
    if not hooks:
        return
    context = {"route": route, "method": method, "path_params": dict(path_params or {})}
    principal_dict = dict(principal)
    for hook in hooks:
        try:
            allowed = hook(principal_dict, permission, context)
        except Exception:  # noqa: BLE001 - a failing scope hook must fail closed
            logger.exception("Resource scope hook failed for permission %s", permission)
            allowed = False
        if allowed is not True:
            raise AppError(403, "FORBIDDEN", "You do not have permission to access this resource.")


# --------------------------------------------------------------------------------------------------
# Explicit route / method -> permission catalog
# --------------------------------------------------------------------------------------------------

ROUTE_PERMISSIONS: dict[tuple[str, str], str] = {}


def _add(permission: str, *entries: str) -> None:
    for entry in entries:
        method, path = entry.split(" ", 1)
        key = (method.strip().upper(), path.strip())
        if key in ROUTE_PERMISSIONS:
            raise RuntimeError(f"Duplicate route permission mapping: {key}")
        if permission not in ROLE_PERMISSIONS[ADMINISTRATOR]:
            raise RuntimeError(f"Unknown permission in route catalog: {permission}")
        ROUTE_PERMISSIONS[key] = permission


_add(METADATA_READ,
     "GET /api/v1/alarms/info","GET /api/v1/alarms/sources","GET /api/v1/alarms/rules",
     "GET /api/v1/alarms/rules/{rule_id}","GET /api/v1/alarms/rules/{rule_id}/revisions",
     "GET /api/v1/alarms/incidents","GET /api/v1/alarms/incidents/{incident_id}","GET /api/v1/alarms/history",
     "GET /api/v1/alarms/counts","GET /api/v1/alarms/filter-options")
_add(CONFIG_WRITE,"POST /api/v1/alarms/rules","PUT /api/v1/alarms/rules/{rule_id}",
     "POST /api/v1/alarms/rules/{rule_id}/duplicate","POST /api/v1/alarms/preview")
_add(CONNECTIONS_OPERATE,"POST /api/v1/alarms/incidents/{incident_id}/ack")

_add(
    HISTORY_READ,
    "GET /api/v1/reports/info",
    "GET /api/v1/reports/sources",
    "GET /api/v1/reports/templates",
    "GET /api/v1/reports/runs",
    "GET /api/v1/reports/runs/{run_id}",
    "GET /api/v1/reports/runs/{run_id}/pdf",
    "GET /api/v1/reports/runs/{run_id}/csv",
    "GET /api/v1/reports/shifts",
)
_add(
    CONFIG_WRITE,
    "POST /api/v1/reports/templates",
    "PUT /api/v1/reports/templates/{report_template_id}",
    "POST /api/v1/reports/templates/{report_template_id}/duplicate",
    "POST /api/v1/reports/templates/preview",
    "POST /api/v1/reports/runs",
    "POST /api/v1/reports/runs/{run_id}/cancel",
    "POST /api/v1/reports/runs/{run_id}/regenerate",
    "GET /api/v1/reports/schedules",
    "POST /api/v1/reports/schedules",
    "PUT /api/v1/reports/schedules/{schedule_id}",
    "POST /api/v1/reports/schedules/preview",
    "POST /api/v1/reports/shifts",
    "PUT /api/v1/reports/shifts/{shift_id}",
    "POST /api/v1/reports/shifts/preview",
)

# Issuing an external credential or previewing its grant requires system administration.
_add(
    ADMIN_SYSTEM,
    "POST /api/v1/data-models/{model_id}/archive",
    "GET /api/v1/integrations/metrics",
    "GET /api/v1/integrations/outputs",
    "POST /api/v1/integrations/outputs",
    "PUT /api/v1/integrations/outputs/{output_id}/state",
    "POST /api/v1/integrations/outputs/{output_id}/test",
    "POST /api/v1/integrations/outputs/{output_id}/duplicate",
    "POST /api/v1/integrations/outputs/{output_id}/rotate-secret",
    "POST /api/v1/integrations/outputs/{output_id}/deliveries/{delivery_id}/replay",
    "GET /api/v1/integrations/outputs/{output_id}/deliveries",
    "GET /api/v1/integrations/model-result-consents",
    "PUT /api/v1/integrations/model-result-consents",
    "GET /api/v1/integrations/applications",
    "POST /api/v1/integrations/applications",
    "PUT /api/v1/integrations/applications/{application_id}/scope",
    "PUT /api/v1/integrations/applications/{application_id}/enabled",
    "POST /api/v1/integrations/applications/{application_id}/keys",
    "POST /api/v1/integrations/applications/{application_id}/keys/{key_id}/rotate",
    "POST /api/v1/integrations/applications/{application_id}/keys/{key_id}/revoke",
    "GET /api/v1/integrations/grants",
    "GET /api/v1/integrations/model-publications",
    "PUT /api/v1/integrations/model-publications/{model_id}/{field_id}",
    "GET /api/v1/integrations/external-exports/model-fields",
    "PUT /api/v1/integrations/external-exports/model-fields/{model_field_id}",
    "GET /api/v1/integrations/external-exports",
    "POST /api/v1/integrations/external-exports/signals/batch",
    "GET /api/v1/integrations/external-exports/assets",
    "PUT /api/v1/integrations/external-exports/assets/{asset_id}",
    "PUT /api/v1/integrations/external-exports/{signal_id}",
    "GET /api/v1/integrations/explorer/info",
    "GET /api/v1/integrations/explorer/openapi.json",
    "POST /api/v1/integrations/explorer/query",
)

# --- self-service authentication (any authenticated role) -----------------------------------------
_add(
    AUTH_SELF,
    "POST /api/v1/auth/logout",
    "GET /api/v1/auth/me",
    "POST /api/v1/auth/password",
)

# --- user/role administration and system-only operations (Administrator) -------------------------
_add(
    ADMIN_USERS,
    "GET /api/v1/admin/users",
    "GET /api/v1/admin/roles",
    "POST /api/v1/admin/users",
    "PATCH /api/v1/admin/users/{user_id}",
    "POST /api/v1/admin/users/{user_id}/password",
)
_add(
    ADMIN_SYSTEM,
    "POST /api/v1/system/browser-trace",
    "POST /api/v1/system/browser-trace/{trace_id}/renew",
    "POST /api/v1/system/browser-trace/{trace_id}/stop",
    "POST /api/v1/system/browser-trace/{trace_id}/rows",
    "GET /api/v1/system/browser-trace/{trace_id}",
    "POST /api/v1/admin/revert-to-zero",
    "GET /api/v1/admin/telemetry-reset/preview",
    "POST /api/v1/admin/telemetry-reset/preview",
    "POST /api/v1/admin/telemetry-reset/execute",
    "GET /api/v1/admin/telemetry-reset/status",
    "GET /api/v1/admin/telemetry-reset/{operation_id}",
    "GET /api/v1/system/health",
    "POST /api/v1/system/diagnostics",
    "PATCH /api/v1/installation/settings",
    "GET /api/software-updates/status",
    "POST /api/software-updates/check",
    "POST /api/software-updates/apply",
)
_add(
    AUDIT_READ,
    "GET /api/v1/audit-events",
)

# --- metadata reads (Viewer and above) ------------------------------------------------------------
_add(
    METADATA_READ,
    "GET /api/v1/commissioning",
    "GET /api/v1/commissioning/{job_id}",
    "GET /api/v1/connections",
    "GET /api/v1/connections/{connection_id}",
    "GET /api/v1/connections/{connection_id}/jobs",
    "GET /api/v1/connector-types",
    "GET /api/v1/connector-types/{protocol}/schema",
    "GET /api/v1/data-models",
    "GET /api/v1/data-models/catalog",
    "GET /api/v1/data-models/rules/functions",
    "GET /api/v1/data-models/usage",
    "GET /api/v1/data-models/{model_id}",
    "POST /api/v1/data-models/preview",
    "POST /api/v1/data-models/validate",
    "GET /api/v1/edges",
    "GET /api/v1/fleet/edges",
    "GET /api/v1/fleet/edges/{edge_id}",
    "GET /api/v1/fleet/edges/{edge_id}/mirrors",
    "GET /api/v1/fleet/edges/{edge_id}/policy",
    "GET /api/v1/fleet/mounted-tree",
    "GET /api/v1/fleet/mounts",
    "GET /api/v1/fleet/pairing/{request_id}",
    "GET /api/v1/formulas",
    "POST /api/v1/formulas/evaluate-preview",
    "POST /api/v1/formulas/validate",
    "GET /api/v1/graph/neighbors",
    "GET /api/v1/data-sources",
    "POST /api/v1/data-sources/resolve",
    "GET /api/v1/data-sources/{point_id}/inspect",
    "GET /api/v1/hierarchy-presets",
    "POST /api/v1/hierarchy-views/{view_id}/validate",
    "POST /api/v1/mappings/preview",
    "POST /api/v1/mappings/validate",
    "GET /api/v1/overview",
    "GET /api/v1/resource-relations",
    "GET /api/v1/resource-types",
    "GET /api/v1/resources",
    "GET /api/v1/resources/duplicates",
    "GET /api/v1/resources/neighbors",
    "GET /api/v1/resources/{resource_id}",
    "GET /api/v1/resources/{resource_id}/archive-impact",
    "GET /api/v1/resources/{resource_id}/promote-impact",
    "GET /api/v1/resources/{resource_id}/delete-impact",
    "GET /api/v1/resources/{resource_id}/references",
    "GET /api/v1/search",
    "GET /api/v1/signals",
    "POST /api/v1/signals/usage",
    "GET /api/v1/signals/{signal_id}/usage",
    "GET /api/v1/sites",
    "GET /api/v1/sites/{site_id}",
    "GET /api/v1/sync/backfill",
    "GET /api/v1/sync/gaps",
    "GET /api/v1/sync/progress",
    "GET /api/v1/sync/quarantine",
    "GET /api/v1/sync/status",
)

# --- history / telemetry reads and exports (Viewer and above) -------------------------------------
_add(
    HISTORY_READ,
    "GET /api/v1/data-models/{model_id}/latest",
    "GET /api/v1/data-models/{model_id}/snapshots",
    "GET /api/v1/historian/events",
    "GET /api/v1/historian/exports",
    "POST /api/v1/historian/exports",
    "GET /api/v1/historian/exports/{export_id}",
    "POST /api/v1/historian/exports/{export_id}/cancel",
    "GET /api/v1/historian/exports/{export_id}/download",
    "POST /api/v1/historian/exports/{export_id}/retry",
    "GET /api/v1/historian/latest",
    "GET /api/v1/historian/query",
    "POST /api/v1/historian/query",
    "GET /api/v1/historian/sources",
    "GET /api/v1/historian/sources/database",
    "GET /api/v1/historian/sources/recorded",
    "GET /api/v1/historian/views",
    "GET /api/v1/historian/views/{view_id}",
    "GET /api/v1/observations/aggregate",
    "GET /api/v1/observations/history",
    "GET /api/v1/observations/latest",
    "GET /api/v1/signals/{signal_id}/latest",
    "POST /api/v1/storage/exports",
)

# --- dashboard reads / previews (Viewer and above) ------------------------------------------------
_add(
    DASHBOARD_READ,
    "GET /api/v1/dashboards",
    "GET /api/v1/dashboards/remote",
    "GET /api/v1/dashboards/remote/{remote_dashboard_id}",
    "POST /api/v1/dashboards/resolve",
    "GET /api/v1/dashboards/sources",
    "GET /api/v1/dashboards/symbol-types",
    "GET /api/v1/dashboards/templates",
    "GET /api/v1/dashboards/templates/{template_id}",
    "GET /api/v1/dashboards/themes",
    "GET /api/v1/dashboards/widget-types",
    "GET /api/v1/dashboards/{dashboard_id}",
    "GET /api/v1/dashboards/{dashboard_id}/export",
    "GET /api/v1/dashboards/{dashboard_id}/published",
    "GET /api/v1/dashboards/{dashboard_id}/revisions",
    "GET /api/v1/dashboards/{dashboard_id}/revisions/{revision}",
    "POST /api/v1/dashboards/{dashboard_id}/validate",
)

# --- storage / historian catalog reads and pure validate/simulate previews (Viewer and above) -----
_add(
    STORAGE_READ,
    "GET /api/v1/storage/designs",
    "GET /api/v1/storage/designs/operations",
    "POST /api/v1/storage/designs/physical-plan",
    "POST /api/v1/storage/designs/simulate",
    "POST /api/v1/storage/designs/validate",
    "GET /api/v1/storage/designs/{design_id}",
    "GET /api/v1/storage/designs/{design_id}/dependencies",
    "GET /api/v1/storage/designs/{design_id}/export",
    "POST /api/v1/storage/designs/{design_id}/physical-plan",
    "POST /api/v1/storage/designs/{design_id}/simulate",
    "POST /api/v1/storage/designs/{design_id}/validate",
    "GET /api/v1/storage/engines",
    "GET /api/v1/storage/health",
    "GET /api/v1/storage/ingestion-health",
    "GET /api/v1/storage/operations",
    "GET /api/v1/storage/operations/{op_id}",
    "GET /api/v1/storage/overview",
    "GET /api/v1/storage/pg/count/{schema}/{table}",
    "GET /api/v1/storage/pg/preview",
    "GET /api/v1/storage/pg/preview/{schema}/{table}",
    "GET /api/v1/storage/pg/relationships",
    "GET /api/v1/storage/pg/schemas",
    "GET /api/v1/storage/pg/status",
    "GET /api/v1/storage/pg/tables",
    "GET /api/v1/storage/pg/tables/{schema}/{table}",
    "GET /api/v1/storage/recording/failures",
    "GET /api/v1/storage/recording/status",
    "GET /api/v1/storage/recording/streams",
    "POST /api/v1/storage/retention/preview",
    "GET /api/v1/storage/sources",
    "GET /api/v1/storage/td/bindings",
    "GET /api/v1/storage/td/bulk-jobs",
    "GET /api/v1/storage/td/bulk-jobs/{job_id}",
    "GET /api/v1/storage/td/catalog",
    "GET /api/v1/storage/td/databases",
    "GET /api/v1/storage/td/databases/{name}",
    "GET /api/v1/storage/td/drafts",
    "GET /api/v1/storage/td/drafts/{draft_id}",
    "POST /api/v1/storage/td/objects/drafts/{draft_id}/plan",
    "POST /api/v1/storage/td/objects/drafts/{draft_id}/simulate",
    "POST /api/v1/storage/td/objects/drafts/{draft_id}/validate",
    "GET /api/v1/storage/td/objects/{object_id:path}",
    "POST /api/v1/storage/td/plan",
    "GET /api/v1/storage/td/stables",
    "POST /api/v1/storage/td/stables/validate",
    "GET /api/v1/storage/td/stables/{stable_id:path}",
    "GET /api/v1/storage/td/stats",
    "GET /api/v1/storage/td/subtables",
    "GET /api/v1/storage/td/subtables/{subtable_id:path}",
    "GET /api/v1/storage/td/summary",
    "GET /api/v1/storage/td/templates",
    "GET /api/v1/storage/td/topology",
    "POST /api/v1/storage/td/validate-name",
)

# --- safe operational controls (Operator, Engineer, Administrator) --------------------------------
_add(
    CONNECTIONS_OPERATE,
    "POST /api/v1/connections/{connection_id}/browse",
    "POST /api/v1/connections/{connection_id}/pause",
    "POST /api/v1/connections/{connection_id}/query-preview",
    "POST /api/v1/connections/{connection_id}/resume",
    "POST /api/v1/connections/{connection_id}/tests",
)
_add(
    MODELS_OPERATE,
    "POST /api/v1/data-models/{model_id}/pause",
    "POST /api/v1/data-models/{model_id}/resume",
)

# --- configuration edits (Engineer and Administrator) ---------------------------------------------
_add(
    CONFIG_WRITE,
    "GET /api/v1/resources/{resource_id}/factory-restructure-impact",
    "POST /api/v1/connections",
    "DELETE /api/v1/connections/{connection_id}",
    "PATCH /api/v1/connections/{connection_id}",
    "POST /api/v1/connections/{connection_id}/capture",
    "POST /api/v1/formulas",
    "POST /api/v1/formulas/{formula_id}/publish",
    "POST /api/v1/hierarchy-views",
    "POST /api/v1/jobs",
    "POST /api/v1/jobs/start-collection",
    "GET /api/v1/jobs/start-collection/{request_id}",
    "DELETE /api/v1/jobs/{job_id}",
    "PATCH /api/v1/jobs/{job_id}",
    "POST /api/v1/resource-relations",
    "POST /api/v1/resource-types",
    "POST /api/v1/resources",
    "POST /api/v1/resources/import",
    "POST /api/v1/resources/import/from-topics",
    "PATCH /api/v1/resources/{resource_id}",
    "DELETE /api/v1/resources/{resource_id}",
    "POST /api/v1/resources/{resource_id}/archive",
    "POST /api/v1/resources/{resource_id}/attributes/reset",
    "POST /api/v1/resources/{resource_id}/clone",
    "POST /api/v1/resources/{resource_id}/insert",
    "POST /api/v1/resources/{resource_id}/move",
    "POST /api/v1/resources/{resource_id}/promote",
    "POST /api/v1/resources/{resource_id}/references",
    "DELETE /api/v1/resources/{resource_id}/references/{reference_id}",
    "POST /api/v1/resources/{resource_id}/restore",
    "POST /api/v1/signals/bulk",
    "POST /api/v1/signals/bulk-action",
    "POST /api/v1/signals/bulk-address",
    "POST /api/v1/signals/bulk-properties",
    "DELETE /api/v1/signals/{signal_id}",
    "PATCH /api/v1/signals/{signal_id}",
    "POST /api/v1/sites",
)

# --- saved historian view edits (Engineer and Administrator) --------------------------------------
_add(
    HISTORY_WRITE,
    "POST /api/v1/historian/views",
    "DELETE /api/v1/historian/views/{view_id}",
    "PATCH /api/v1/historian/views/{view_id}",
    "POST /api/v1/historian/views/{view_id}/duplicate",
)

# --- dashboard edits (Engineer and Administrator) -------------------------------------------------
_add(
    DASHBOARD_WRITE,
    "POST /api/v1/dashboards",
    "POST /api/v1/dashboards/import",
    "POST /api/v1/dashboards/templates",
    "DELETE /api/v1/dashboards/templates/{template_id}",
    "PATCH /api/v1/dashboards/templates/{template_id}",
    "DELETE /api/v1/dashboards/{dashboard_id}",
    "PATCH /api/v1/dashboards/{dashboard_id}",
    "POST /api/v1/dashboards/{dashboard_id}/archive",
    "POST /api/v1/dashboards/{dashboard_id}/duplicate",
    "POST /api/v1/dashboards/{dashboard_id}/publish",
    "POST /api/v1/dashboards/{dashboard_id}/restore",
    "POST /api/v1/dashboards/{dashboard_id}/unarchive",
)

# --- data-model edits (Engineer and Administrator) ------------------------------------------------
_add(
    MODELS_WRITE,
    "POST /api/v1/data-models",
    "DELETE /api/v1/data-models/{model_id}",
    "PATCH /api/v1/data-models/{model_id}",
    "POST /api/v1/data-models/{model_id}/duplicate",
)

# --- storage catalog / DDL edits (Engineer and Administrator) -------------------------------------
_add(
    STORAGE_WRITE,
    "POST /api/v1/storage/designs",
    "POST /api/v1/storage/designs/bulk",
    "POST /api/v1/storage/designs/import",
    "PATCH /api/v1/storage/designs/{design_id}",
    "PUT /api/v1/storage/designs/{design_id}",
    "POST /api/v1/storage/designs/{design_id}/archive",
    "POST /api/v1/storage/designs/{design_id}/duplicate",
    "POST /api/v1/storage/designs/{design_id}/pause",
    "POST /api/v1/storage/designs/{design_id}/publish",
    "POST /api/v1/storage/designs/{design_id}/restore",
    "POST /api/v1/storage/designs/{design_id}/resume",
    "POST /api/v1/storage/td/databases",
    "DELETE /api/v1/storage/td/drafts/{draft_id}",
    "POST /api/v1/storage/td/objects/drafts",
    "PATCH /api/v1/storage/td/objects/drafts/{draft_id}",
    "POST /api/v1/storage/td/objects/drafts/{draft_id}/publish",
    "DELETE /api/v1/storage/td/objects/{object_id:path}",
    "PATCH /api/v1/storage/td/objects/{object_id:path}",
    "POST /api/v1/storage/td/objects/{object_id:path}/alter",
    "POST /api/v1/storage/td/objects/{object_id:path}/pause",
    "POST /api/v1/storage/td/objects/{object_id:path}/resume",
    "POST /api/v1/storage/td/objects/{object_id:path}/retire",
    "POST /api/v1/storage/td/stables",
    "POST /api/v1/storage/td/subtables",
    "POST /api/v1/storage/td/subtables/bulk",
)

# --- fleet, sync, retention and installation administration (Administrator) -----------------------
_add(
    FLEET_WRITE,
    "POST /api/v1/fleet/edges/pair",
    "POST /api/v1/fleet/edges/probe",
    "PATCH /api/v1/fleet/edges/{edge_id}",
    "POST /api/v1/fleet/edges/{edge_id}/dashboards/{dashboard_id}/duplicate",
    "POST /api/v1/fleet/edges/{edge_id}/mount",
    "POST /api/v1/fleet/edges/{edge_id}/mount/detach",
    "POST /api/v1/fleet/edges/{edge_id}/mount/preview",
    "POST /api/v1/fleet/edges/{edge_id}/pause",
    "PUT /api/v1/fleet/edges/{edge_id}/policy",
    "POST /api/v1/fleet/edges/{edge_id}/resume",
    "POST /api/v1/fleet/edges/{edge_id}/revoke",
    "POST /api/v1/fleet/edges/{edge_id}/rotate-credential",
    "POST /api/v1/fleet/edges/{edge_id}/test",
    "POST /api/v1/fleet/pairing-code",
    "POST /api/v1/fleet/pairing-code/revoke",
)
_add(
    SYNC_WRITE,
    "POST /api/v1/sync/backfill",
    "POST /api/v1/sync/backfill/preview",
    "POST /api/v1/sync/backfill/{job_id}/cancel",
    "POST /api/v1/sync/connect",
    "POST /api/v1/sync/disconnect",
    "POST /api/v1/sync/pairing-code",
    "POST /api/v1/sync/pairing-code/revoke",
    "POST /api/v1/sync/pause",
    "POST /api/v1/sync/push-catalog",
    "POST /api/v1/sync/quarantine/{item_id}/retry",
    "POST /api/v1/sync/resume",
    "POST /api/v1/sync/run-once",
    "PATCH /api/v1/sync/sharing",
    "POST /api/v1/sync/test",
)
_add(
    RETENTION_WRITE,
    "POST /api/v1/retention-policies",
    "POST /api/v1/retention-policies/{policy_id}/enable",
    "POST /api/v1/retention-policies/{policy_id}/execute",
    "POST /api/v1/retention-policies/{policy_id}/preview",
)


#: Explicit path parameters that identify a tenant-owned row; the HTTP dependency verifies the
#: row belongs to the authenticated principal's tenant before the handler runs.  Ambiguous path
#: parameters (e.g. generic job_id/view_id) and body IDs remain validated by the tenant-scoped
#: service queries of their routes and are not guessed here.
PATH_OBJECT_TABLES: dict[str, str] = {
    "connection_id": "connections",
    "resource_id": "resources",
    "signal_id": "signal_definitions",
    "site_id": "sites",
    "dashboard_id": "dashboards",
    "remote_dashboard_id": "replica_dashboards",
    "template_id": "dashboard_templates",
    "report_template_id": "report_templates",
    "model_id": "output_groups",
    "edge_id": "fleet_installations",
    "policy_id": "retention_policies",
    "export_id": "export_jobs",
    "design_id": "storage_designs",
    "draft_id": "storage_object_drafts",
    "user_id": "admin_accounts",
}


def explicit_path_object_refs(path_params: Mapping[str, Any]) -> list[tuple[str, str, UUID]]:
    """Return ``(parameter, table, uuid)`` for explicit tenant-scoped path IDs."""
    refs: list[tuple[str, str, UUID]] = []
    for parameter, table in PATH_OBJECT_TABLES.items():
        raw = path_params.get(parameter)
        if raw is None or raw == "":
            continue
        try:
            object_id = UUID(str(raw))
        except (ValueError, AttributeError, TypeError):
            continue
        refs.append((parameter, table, object_id))
    return refs


def permission_for_route(method: str, route_path: str) -> str | None:
    """Explicit route/method lookup.  ``None`` means default-deny."""
    if not route_path:
        return None
    return ROUTE_PERMISSIONS.get((method.upper(), route_path))


def authorize_request(
    principal: Mapping[str, Any],
    method: str,
    route_path: str,
    *,
    path_params: Mapping[str, Any] | None = None,
) -> str:
    """Central authorization check used by the HTTP ``admin`` dependency.

    Raises 403 ``FORBIDDEN`` when the route/method is not explicitly mapped, when the principal
    role is not in the fixed catalog, or when the role lacks the mapped permission.  Resource-scope
    hooks run after the role check.
    """
    canonical = normalize_role(principal.get("role"))
    if canonical is None:
        raise AppError(403, "FORBIDDEN", "You do not have permission to perform this action.")
    permission = permission_for_route(method, route_path)
    if permission is None:
        raise AppError(403, "FORBIDDEN", "This endpoint is not available for your role.")
    if legacy_0026_compat_enabled():
        if canonical != ADMINISTRATOR:
            raise AppError(403, "FORBIDDEN", "Legacy schema compatibility mode only supports the built-in Administrator.")
        if permission == ADMIN_USERS:
            raise AppError(
                503,
                "FEATURE_UNAVAILABLE",
                "User and role management requires schema 0027_rbac_roles.",
            )
    if not has_permission(canonical, permission):
        raise AppError(403, "FORBIDDEN", "You do not have permission to perform this action.")
    enforce_object_scope(
        principal,
        permission,
        route=route_path,
        method=method.upper(),
        path_params=path_params,
    )
    return permission


def stream_access_allowed(role: str | None) -> bool:
    """Whether a role may open the read-only ``/stream`` WebSocket."""
    return has_any_permission(role, (HISTORY_READ, METADATA_READ))


def stream_op_allowed(role: str | None, op: str) -> bool:
    """Subscription operations allowed for a role (Administrator keeps all legacy subscriptions)."""
    canonical = normalize_role(role)
    if canonical is None:
        return False
    if canonical == ADMINISTRATOR:
        return op in {
            "subscribe",
            "subscribe_models",
            "subscribe_subtables",
            "subscribe_catalog",
            "subscribe_health",
            "ping",
        }
    requirements: dict[str, tuple[str, ...]] = {
        "subscribe": (HISTORY_READ, METADATA_READ),
        "subscribe_models": (METADATA_READ, HISTORY_READ),
        "subscribe_subtables": (STORAGE_READ, HISTORY_READ),
        "subscribe_catalog": (METADATA_READ,),
        "subscribe_health": (METADATA_READ, HISTORY_READ),
        "ping": (AUTH_SELF,),
    }
    needed = requirements.get(op)
    if needed is None:
        return False
    return has_any_permission(canonical, needed)


def stream_message_allowed(role: str | None, message: Mapping[str, Any]) -> bool:
    """Filter hub messages so non-admin roles never receive admin/secret/unknown event kinds."""
    canonical = normalize_role(role)
    if canonical is None:
        return False
    if canonical == ADMINISTRATOR:
        return True
    msg_type = str(message.get("type") or "")
    if msg_type in {
        "subscribed",
        "subscribed_models",
        "catalog_subscribed",
        "subscribed_health",
        "pong",
        "error",
        "heartbeat",
        "resync",
    }:
        return True
    if msg_type in {"latest", "health"}:
        return has_any_permission(canonical, (HISTORY_READ, METADATA_READ))
    if msg_type == "subtable_row":
        return has_any_permission(canonical, (STORAGE_READ, HISTORY_READ))
    if msg_type == "catalog_changed":
        return has_permission(canonical, METADATA_READ)
    if msg_type in {"model_body", "model_event"}:
        return has_any_permission(
            canonical,
            (METADATA_READ, HISTORY_READ, MODELS_WRITE, MODELS_OPERATE),
        )
    # Anything else (admin notices, secrets, future privileged event kinds) is denied.
    return False


def require_permanent_delete() -> None:
    from factorix.platform.settings import get_settings
    from factorix.platform.errors import AppError
    if not get_settings().permanent_delete_enabled:
        raise AppError(409,"DELETE_UNAVAILABLE","Permanent deletion is unavailable until recovery and deletion checks are verified.")
