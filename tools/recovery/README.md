# `tools/recovery` — G3 coordinated encrypted backup + guarded restore (vertical slice)

This package is a bounded, stdlib + `cryptography` implementation for coordinated encrypted
backup and guarded restore. It starts no daemon, implements no custom cryptography, and does not
modify any G1/G2/G4 files, application code, Rust orchestration or existing infrastructure scripts.

## Security and truthful limits

- **No TDE / HSM / offsite claim.** AES-256-GCM protects the archive file with caller-supplied
  key material. There is no transparent database encryption, HSM custody, remote replication or
  physical WAL/PITR guarantee. `pg_dump -Fc` is a logical snapshot.
- **Key custody is external.** Generate a key with `python -m tools.recovery gen-key --key-file
  PATH` (32-byte CSPRNG key, 0600 in a 0700 directory) or pass a passphrase file (scrypt via
  `cryptography`). The key/passphrase is never stored in the archive and is never passed in argv.
  Losing it makes the backup unrecoverable; leaking it compromises confidentiality.
- **Archive format** (`tools/recovery/archive.py`): header magic `FXRECBAK`, version 1, canonical
  header JSON (cipher, chunk size, key id, KDF), then streaming records. Every chunk uses a unique
  12-byte nonce (random 4-byte prefix + 8-byte counter) and AES-256-GCM. The manifest is an
  encrypted trailer whose plaintext SHA-256 is declared and included in AAD together with a
  SHA-256 transcript of all data records; data chunks are bound by AAD to the header digest,
  index, final flag and length. Tampering, truncation, trailing bytes, wrong key/passphrase and
  duplicate nonces fail closed. Plaintext is never dumped to a temporary file: streams go straight
  into the encryptor (and `pg_restore` reads decrypted bytes directly from a verified pipe).
- **Owner-only filesystem.** Outputs/state use 0700 directories and 0600 files; symlinks are
  refused with `O_NOFOLLOW`/`lstat` checks; overwrite is refused with `O_EXCL`/`os.link`.
- **Manifest:** backup id, created_at, schema/cutoff metadata, source release / optional exact
  image IDs, redacted/hashed target identities, per-file length + SHA-256, restore compatibility
  and truthful limitations. All five component keys are always present:
  `postgres`, `tdengine`, `rmq`, `spool`, `config_identity`. Unsupported components are explicit
  `NOT_APPLICABLE` entries with reasons (never silently omitted).

## Components in this slice

| Component | Status | Implementation |
|---|---|---|
| `postgres` | Real | `pg_dump -Fc` streamed from a disposable container into the archive; restore only into a fresh, explicitly allowed synthetic target via `pg_restore --single-transaction --exit-on-error` (no `--clean`). Verifies schema/owner/role fingerprints + per-table row counts and deterministic text-order checksums against the manifest. |
| `spool` | Real | SQLite online backup API into `:memory:` + `serialize()` (bounded, no plaintext temp file); restore via verified extraction to a fresh directory. |
| `config_identity` | Real | Bounded regular-file tree backup/restore (symlinks and special files refused); 0600 outputs. |
| `tdengine` | Staged, explicit `NOT_APPLICABLE` | No `taosdump` export/restore in this slice; reason recorded in manifest. |
| `rmq` | Staged, explicit `NOT_APPLICABLE` | No RabbitMQ definitions/backlog export/restore in this slice; reason recorded in manifest. |

PostgreSQL passwords are passed to `psql`/`pg_dump`/`pg_restore` via inherited environment
(`docker exec -e PGPASSWORD` without a value on argv) or owner-only files. Passwords never appear
in argv, logs or exceptions; stderr is sanitized before raising.

## Maintenance barrier participant protocol (`tools/recovery/barrier.py`)

Non-destructive coordination (no telemetry reset, no data write):

- Coordinator `acquire()` atomically creates a lease in a 0700 state directory with a monotonic
  fencing `epoch`, random token, TTL and optional `block_reads` flag. An active lease rejects
  another acquisition (`BarrierHeld`); an expired lease can be taken over at epoch+1.
- `heartbeat(lease)` extends expiry only if token+epoch still match and the lease is not expired;
  `release(lease)` deletes only the matching lease. Stale leases get `FencedOut`.
- Participants call `register()`, check `check_write()` / `check_read()` before new operations
  (raising `MaintenanceActive` while the barrier is active), and explicitly `ack_pause(lease)` after
  draining. The coordinator calls `wait_for_participants(lease, ...)` before taking the cutoff;
  after release participants call `resume()`. Participant state files live in the 0700 state dir.
- State transitions are serialized by a POSIX `flock` mutex. An optional advisory mutex (for
  example `PgAdvisoryMutex` using `pg_try_advisory_lock(<derived signed key>)` over a persistent
  `psql` session in the disposable PostgreSQL container) gates distributed acquisition and matches
  the existing application advisory-lock style.

## Restore guards

- Docker helpers only accept containers named `fxrec-test-*` with label
  `factorix.recovery.test=true` (optionally a matching `factorix.recovery.run` label), require no
  published host ports, and refuse production/appliance names such as `dangtai-iiot-platform`,
  `factorix-*`, `dangtai-*`, `fxweb-*`.
- PostgreSQL restore requires: fresh database (no user relations), matching PostgreSQL major from
  manifest, and an owner-only `--allow-marker-file` containing `restore-allow v1 <target
  fingerprint>` computed from the target container/database identity. No `--clean` or overwrite
  path exists. File restore requires a nonexistent/fresh destination directory.

CLI entrypoints: `python -m tools.recovery gen-key|target-id|backup|verify|restore`.
Tests: `pytest tests/recovery` (offline unit tests plus a real disposable PostgreSQL 17 container
integration test when Docker + `postgres:17-alpine` are available; the integration test skips with
an explicit reason otherwise).

## Not implemented here / remaining for full coordinated recovery

- Full coordinated TDengine export/restore, RabbitMQ definitions/backlog drain/restore, and
  PostgreSQL/RabbitMQ/outbox saga reconciliation.
- Host lifecycle/appliance integration, Rust orchestration, application-side participant hooks.
- Cross-component atomic restore: PostgreSQL restore and file extraction are separate guarded
  steps; there is no distributed transaction rolling back one after the other succeeds.
- Long-running coordinated cutoffs need participant/coordinator heartbeats covering the whole
  dump duration (the CLI heartbeat is explicit around the snapshot, not a daemon).
- Cluster-global PostgreSQL role/password dump and restore (only logical database objects; owner
  roles must already exist in the fresh target cluster, verified by fingerprint).
- Streaming large spools beyond the in-memory snapshot bound; production key custody/rotation and
  offsite storage are operator responsibilities, not claims of this slice.
