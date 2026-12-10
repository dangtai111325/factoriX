# Single-admin authentication, sessions, CSRF and password policy

Operator authentication: a single administrator account per installation, cookie sessions, CSRF protection, password reset, and the audit trail of administrative actions.

## What it owns

- Login, logout, bootstrap and password-reset flows.
- Session and CSRF cookie handling, and the dependency that guards every mutating route.
- Password hashing and token hashing primitives.

## Entry points

- [apps/center/src/factorix/modules/identity.py](../../../apps/center/src/factorix/modules/identity.py)
- [apps/center/src/factorix/platform/security.py](../../../apps/center/src/factorix/platform/security.py)
- [apps/center/src/factorix/transport/http/routers/auth.py](../../../apps/center/src/factorix/transport/http/routers/auth.py)
- [apps/center/src/factorix/transport/http/deps.py](../../../apps/center/src/factorix/transport/http/deps.py)
- [apps/center/src/factorix/domain/passwords.py](../../../apps/center/src/factorix/domain/passwords.py)

## Where the data lives

- The admin identity and password hash are PostgreSQL rows.
- Sessions are opaque tokens; the browser holds them in the fx_session cookie and the CSRF secret in fx_csrf.
- Reset tokens are stored hashed and expire.

## How to verify

- [apps/center/tests/unit/test_auth_sessions.py](../../../apps/center/tests/unit/test_auth_sessions.py)
- [apps/center/tests/unit/test_auth_status_boot_and_static_gzip.py](../../../apps/center/tests/unit/test_auth_status_boot_and_static_gzip.py)
- [apps/center/tests/unit/test_gate.py](../../../apps/center/tests/unit/test_gate.py)
- [apps/center/tests/unit/test_safety_guards.py](../../../apps/center/tests/unit/test_safety_guards.py)

## Related flows

- `session-csrf` — Signing in and every write that follows: session cookie plus CSRF header

## Invariants that hold here

- `csrf-on-mutations` — Every mutating call carries a session and a CSRF token

## Gotchas

- There is one admin account by design. Roles exist for machines and for read-only paths, not for multiple human operators.
- The legacy zero-revert path is permanently disabled; do not re-enable it when touching identity code.
- CSRF is double-submit and applies to state-changing methods only: outside GET, HEAD and OPTIONS the cookie and the X-CSRF-Token header must match, and a missing header is a 403 rather than a redirect. A plain GET is authenticated but not CSRF-checked.
