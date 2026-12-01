# Installation & Role Capabilities Contract (Phase 1)

## Singleton Profile (`installation_profile`)

PostgreSQL stores exactly one row (`singleton_id = 1 CHECK (singleton_id = 1)`):
- `installation_id UUID NOT NULL UNIQUE`: permanent node UUID distinct from `tenant_id`.
- `role TEXT NOT NULL CHECK (role IN ('EDGE', 'CENTER'))`: immutable after setup.
- `display_name TEXT NOT NULL`: trimmed, 1–100 printable characters, no control chars.
- `timezone TEXT NOT NULL DEFAULT 'UTC'`: validated IANA `ZoneInfo` identifier.
- `advertised_endpoint TEXT NULL`: optional `https://host[:port][/path]` URL without credentials, query, or fragment.
- `tls_fingerprint TEXT NULL`: lowercase hex SHA-256 of `{data_dir}/tls/server.crt`.
- `version INTEGER NOT NULL DEFAULT 1`: optimistic lock counter for `PATCH /api/v1/installation/settings`.

Migration `0016_installation_profile` automatically backfills upgraded initialized nodes (`EXISTS (SELECT 1 FROM admin_accounts WHERE disabled_at IS NULL)`) as `EDGE` once and drops retired legacy tables (`edge_enrollment_tokens`, `deployment_events`, `configuration_releases`, `configuration_drafts`, `edge_nodes`). Fresh empty databases remain uninitialized (`setup_required = true`).

## Role Capabilities (`capabilities_for_role(role)`)

| Capability | EDGE | CENTER |
|---|---|---|
| `can_collect_ot` | `true` | `false` |
| `can_manage_local_resources` | `true` | `false` |
| `can_pair_as_edge` | `true` | `false` |
| `can_manage_fleet` | `false` | `true` |
| `can_manage_enterprise_resources` | `false` | `true` |
| `can_execute_owned_models` | `true` | `true` |
| `can_manage_local_storage` | `true` | `true` |
| `can_view_mirrors` | `false` | `true` |

Denied routes fail closed with HTTP `403` and `error.code = "ROLE_NOT_SUPPORTED"` and emit a secret-free `CAPABILITY_DENIED` audit event.

## HTTP Endpoints

- `GET /api/v1/installation`
  - Unauthenticated: `{ "initialized": boolean, "setup_required": boolean }`
  - Authenticated (`fx_session` cookie): `{ "initialized": true, "setup_required": false, "installation_id", "role", "display_name", "timezone", "advertised_endpoint", "tls_fingerprint", "schema_version", "version", "initialized_at", "updated_at", "capabilities": {...} }`
- `POST /api/v1/installation/setup` (`201`, gated by `X-Bootstrap-Token` when configured)
  - Body: `{ "role", "display_name", "timezone", "advertised_endpoint?", "idempotency_key?", "admin": { "login", "email", "password", "full_name", "locale" } }`
  - Atomically runs under `pg_advisory_xact_lock` + `SET LOCAL synchronous_commit = on`: bootstraps admin + inserts singleton profile + ensures `{data_dir}/tls/server.{crt,key}`.
  - Retrying with the exact same `idempotency_key` and content hash returns the existing profile (`201` idempotent). Conflicting re-setup returns `409 ALREADY_INITIALIZED`.
- `PATCH /api/v1/installation/settings` (authenticated admin + CSRF)
  - Body (`extra="forbid"`, `role` & `installation_id` rejected with `422`): `{ "expected_version", "display_name?", "timezone?", "advertised_endpoint?" }`
  - Stale `expected_version` returns `409 VERSION_CONFLICT`.

## Listeners & Role-Aware Supervision

- Local UI stays reachable on HTTP `:8080`.
- Per-installation ECDSA P-256 self-signed certificate is provisioned under `{data_dir}/tls/` (`server.crt`, `server.key`, `fingerprint.sha256`) and served over HTTPS `:8443` for LAN pairing and replication.
- `infrastructure/docker/entrypoint.sh` starts `factorix_acquisition` and `factorix.ingestion` **only** after `installation_profile.role = 'EDGE'` is persisted. `CENTER` keeps local OT workers disabled, and `/health/ready` checks local OT worker heartbeats only in `EDGE` mode.
