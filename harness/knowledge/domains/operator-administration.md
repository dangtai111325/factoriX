# Role-based console, account management, audit and system health

Five fixed human roles map to server-enforced route permissions. Administrators manage users and appliance settings; audit and health pages project only authorized diagnostics. Opt-in browser tracing has explicit measurement boundaries.

## Investigating a change

Resolve the authenticated user, current fixed role and permission required by the route. Check server authorization as well as menu visibility. Edge and Center identify installation roles separately from user roles.

The last active Administrator cannot be disabled or demoted. Look for USER_UPDATE_DENIED with LAST_ADMIN and the actor and target IDs. Successful role changes, account disablement and password reset revoke existing sessions. Verify these changes against the user audit rather than the navigation state.

## Source

- [permissions.py](../../../apps/center/src/factorix/platform/permissions.py)
- [auth.py](../../../apps/center/src/factorix/transport/http/routers/auth.py)
- [audit.py](../../../apps/center/src/factorix/transport/http/routers/audit.py)
- [system_health.py](../../../apps/center/src/factorix/transport/http/routers/system_health.py)
- [UsersPage.tsx](../../../apps/web/src/features/administration/UsersPage.tsx)
- [SystemSettingsPage.tsx](../../../apps/web/src/features/administration/SystemSettingsPage.tsx)

## Tests

- [test_authorization_and_audit.py](../../../apps/center/tests/unit/test_authorization_and_audit.py)
- [test_admin_audit_search.py](../../../apps/center/tests/unit/test_admin_audit_search.py)
- [test_system_health.py](../../../apps/center/tests/unit/test_system_health.py)
- [test_browser_trace.py](../../../apps/center/tests/unit/test_browser_trace.py)

## Evidence boundary

System Health and browser traces cover measured stages. Source timing, transport timing and browser render timing may be unavailable independently.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
