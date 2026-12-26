"""J01: explicit role decisions and installation capabilities remain fail-closed."""
import pytest

from factorix.application.installation.capabilities import capabilities_for_role
from factorix.platform import permissions as p
from factorix.platform.errors import AppError


@pytest.mark.parametrize("role", p.ROLE_CATALOG)
def test_all_mapped_routes_follow_role_permission(role, monkeypatch):
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    allowed = set(p.permissions_for_role(role))
    for (method, route), permission in p.ROUTE_PERMISSIONS.items():
        if permission in allowed:
            assert p.authorize_request({"role": role}, method, route) == permission
        else:
            with pytest.raises(AppError) as exc:
                p.authorize_request({"role": role}, method, route)
            assert exc.value.status == 403


@pytest.mark.parametrize("role", (*p.ROLE_CATALOG, "UNKNOWN"))
def test_unmapped_and_wrong_method_are_denied(role, monkeypatch):
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    for method, route in [("DELETE", "/api/v1/alarms/counts"), ("GET", "/api/v1/not-registered")]:
        with pytest.raises(AppError) as exc:
            p.authorize_request({"role": role}, method, route)
        assert exc.value.status == 403


def test_installation_capabilities_are_separate_from_user_permissions():
    edge, center = capabilities_for_role("EDGE"), capabilities_for_role("CENTER")
    assert edge["can_collect_ot"] and not center["can_collect_ot"]
    assert center["can_manage_fleet"] and not edge["can_manage_fleet"]
    assert edge["can_manage_local_storage"] and center["can_manage_local_storage"]
    with pytest.raises(AppError):
        capabilities_for_role("UNKNOWN")


def test_navigation_relevant_permissions():
    expected = {
        ("GET", "/api/v1/alarms/counts"): p.METADATA_READ,
        ("POST", "/api/v1/alarms/incidents/{incident_id}/ack"): p.CONNECTIONS_OPERATE,
        ("GET", "/api/v1/reports/info"): p.HISTORY_READ,
        ("GET", "/api/v1/reports/schedules"): p.CONFIG_WRITE,
        ("GET", "/api/v1/integrations/explorer/info"): p.ADMIN_SYSTEM,
        ("GET", "/api/v1/system/health"): p.ADMIN_SYSTEM,
        ("GET", "/api/v1/admin/users"): p.ADMIN_USERS,
        ("GET", "/api/v1/audit-events"): p.AUDIT_READ,
    }
    for (method, route), permission in expected.items():
        assert p.permission_for_route(method, route) == permission
