# Pairing, Trust & Fleet Contract (Phase 2)

## Tables (`0017_fleet_trust_and_pairing`)
- `fleet_installations`: unique `(tenant_id, origin_installation_id)`; distinct `id` vs `origin_installation_id`; tracks `enrollment_state`, `link_status`, `runtime_health`, `sync_state`, `desired_paused`, `desired_policy_revision`, `applied_policy_revision`, `last_seen_at`, `last_successful_sync_at`.
- `peer_trust`: sensitive table (blocked from `factorix_explorer_ro`); stores SHA-256 `token_hash` on Center (`CENTER_TO_EDGE`) and Fernet-encrypted `encrypted_token` on Edge (`EDGE_TO_CENTER`), enforcing at most one active `EDGE_TO_CENTER` binding via partial unique index.
- `pairing_sessions`: sensitive table; stores only `hash_token(pairing_code)`, 10-min TTL, max 5 failed attempts (`429 PAIRING_LOCKED`), atomic reservation before network calls.
- `edge_mounts`: one active mount per paired Edge under a Center-owned parent (`UNBOUND | ACTIVE | SCOPE_CONFLICT | DETACHED`).

## Security & Handshake
- Endpoint validator enforces strict `host[:port]` and `https://` parsing, blocks link-local/metadata/multicast/unspecified/loopback (unless `FACTORIX_ALLOW_LOOPBACK_PEERS=1`), honors `FACTORIX_MANAGEMENT_NETWORKS`, pins resolved IP, disables redirects, bounds timeouts, and verifies the peer X.509 SHA-256 certificate fingerprint BEFORE sending pairing codes or Bearer tokens (`TLS_FINGERPRINT_MISMATCH`).
- Human routes (`GET/POST/PATCH /api/v1/fleet/*`, `/api/v1/sync/*`) require admin cookie + CSRF and role capabilities (`can_manage_fleet` / `can_pair_as_edge`).
- Machine routes (`/api/v1/replication/*`) require TLS (`:8443`) and scoped `Authorization: Bearer <token>` on `peer_trust`; cookies are never accepted.
