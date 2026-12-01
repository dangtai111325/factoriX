"""Pure role-to-capability mapping for Edge and Center installations."""

from __future__ import annotations

from factorix.platform.errors import AppError

ROLES = frozenset({"EDGE", "CENTER"})

ALL_CAPABILITIES = (
    "can_collect_ot",
    "can_manage_local_resources",
    "can_pair_as_edge",
    "can_manage_fleet",
    "can_manage_enterprise_resources",
    "can_execute_owned_models",
    "can_manage_local_storage",
    "can_view_mirrors",
)

_ROLE_CAPABILITIES: dict[str, dict[str, bool]] = {
    "EDGE": {
        "can_collect_ot": True,
        "can_manage_local_resources": True,
        "can_pair_as_edge": True,
        "can_manage_fleet": False,
        "can_manage_enterprise_resources": False,
        "can_execute_owned_models": True,
        "can_manage_local_storage": True,
        "can_view_mirrors": False,
    },
    "CENTER": {
        "can_collect_ot": False,
        "can_manage_local_resources": False,
        "can_pair_as_edge": False,
        "can_manage_fleet": True,
        "can_manage_enterprise_resources": True,
        "can_execute_owned_models": True,
        "can_manage_local_storage": True,
        "can_view_mirrors": True,
    },
}


def capabilities_for_role(role: str) -> dict[str, bool]:
    """Return an immutable-copy capability map derived strictly from persisted role."""
    normalized = (role or "").strip().upper()
    caps = _ROLE_CAPABILITIES.get(normalized)
    if caps is None:
        raise AppError(
            422,
            "INVALID_ROLE",
            "Deployment role must be EDGE or CENTER.",
            field_errors={"role": "Must be EDGE or CENTER."},
        )
    return dict(caps)
