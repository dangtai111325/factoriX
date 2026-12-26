# Operator authentication, sessions, CSRF and password policy

First-run bootstrap creates an Administrator. Named operators sign in with individual accounts. The protected Console routes resolve the current role and enforce route permissions. See [operator administration](operator-administration.md).

## What it owns

- Login, logout, bootstrap and password-reset flows.
- Session and CSRF cookie handling, and the dependency that guards cookie-authenticated Console writes.
- Password hashing and token hashing primitives.

## Entry points

- [apps/center/src/factorix/modules/identity.py](../../../apps/center/src/factorix/modules/identity.py)
- [apps/center/src/factorix/platform/security.py](../../../apps/center/src/factorix/platform/security.py)
- [apps/center/src/factorix/transport/http/routers/auth.py](../../../apps/center/src/factorix/transport/http/routers/auth.py)
- [apps/center/src/factorix/transport/http/deps.py](../../../apps/center/src/factorix/transport/http/deps.py)
- [apps/center/src/factorix/domain/passwords.py](../../../apps/center/src/factorix/domain/passwords.py)

## Where the data lives

- User identities, assigned roles and password hashes are stored in PostgreSQL.
- Sessions are opaque tokens; the browser holds them in the fx_session cookie and the CSRF secret in fx_csrf.
- Reset tokens are stored hashed and expire.

## How to verify

- [apps/center/tests/unit/test_auth_sessions.py](../../../apps/center/tests/unit/test_auth_sessions.py)
- [apps/center/tests/unit/test_auth_status_boot_and_static_gzip.py](../../../apps/center/tests/unit/test_auth_status_boot_and_static_gzip.py)
- [apps/center/tests/unit/test_gate.py](../../../apps/center/tests/unit/test_gate.py)
- [apps/center/tests/unit/test_safety_guards.py](../../../apps/center/tests/unit/test_safety_guards.py)

## Related flows

- `session-csrf` — Signing in and writing through a Console session

## Invariants that hold here

- `csrf-on-mutations` — Protected Console writes require a session and CSRF token

## Gotchas

- Administrator, Engineer, Operator, Viewer and Auditor are fixed user roles. Account management protects the last active Administrator. API keys have separate application scopes. See the [permission matrix](../../../apps/center/src/factorix/platform/permissions.py) and [authorization tests](../../../apps/center/tests/unit/test_authorization_and_audit.py).
- The legacy zero-revert path is permanently disabled; do not re-enable it when touching identity code.
- CSRF is double-submit and applies to state-changing methods only: outside GET, HEAD and OPTIONS the cookie and the X-CSRF-Token header must match, and a missing header is a 403 rather than a redirect. A plain GET is authenticated but not CSRF-checked.
