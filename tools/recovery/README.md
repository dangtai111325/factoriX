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
- **Archive format v2** (`tools/recovery/archive.py`): header magic `FXRECBAK`, version 2, canonical
  header JSON (cipher, chunk size, root `key_id`, KDF descriptor, fresh CSPRNG 32-byte
  `archive_salt`), then streaming records. Format v1 is explicitly rejected by every reader (no
  fallback; no v1 artifacts were released). The AES-256-GCM key is **not** the master key directly:
  it is derived per archive with library `HKDF-SHA256` from the 32-byte key-file master (or scrypt
  passphrase root) using the authenticated `archive_salt` and fixed domain-separation info
  `FactoriX-Recovery-Archive-Key-v2\0`. `age`/`pyrage` was not present in the offline dependency
  set, so maintained `cryptography` primitives (HKDF-SHA256 + AES-256-GCM) are used. Every chunk
  uses a unique 12-byte nonce (random 4-byte prefix + 8-byte counter) and AES-256-GCM. The manifest
  is an encrypted trailer whose plaintext SHA-256 is declared and included in AAD together with a
  SHA-256 transcript of all data records; data chunks are bound by AAD to the header digest
  (including salt), index, final flag and length. Tampering, salt tamper, truncation, trailing
  bytes, wrong key/passphrase, repeated nonces and unknown versions fail closed. Plaintext is never
  dumped to a temporary file: streams go straight into the encryptor.
- **Single-descriptor TOCTOU defense.** `scan_archive` opens the archive once (`O_NOFOLLOW`,
  owner-only, regular file) and returns a `VerifiedArchive` holding that open descriptor. All later
  passes (manifest scan, per-file hash verify, extraction, `iter_file`/`pg_restore` streaming) use
  the same descriptor via positional reads, never reopening by path; the exact bytes are
  re-authenticated (GCM + AAD + file SHA-256) during streaming, and a mismatch raises before the
  final chunk is delivered. `pg_restore` uses `--single-transaction`; if the stream raises mid-way
  the process is killed before commit and the target transaction rolls back.
- **Owner-only filesystem.** Outputs/state use 0700 directories and 0600 files; symlinks are
  refused with `O_NOFOLLOW`/`lstat` checks; overwrite is refused with `O_EXCL`/`os.link`.
- **Manifest completeness is explicit.** The manifest records `completeness` (`complete` or
  `partial`) and `scope` (`mode=full` vs `mode=drill_subset, explicit=true` with
  `included_components`/`excluded_components` reasons). Any placeholder or `NOT_APPLICABLE`
  component forces `completeness=partial`; a complete manifest requires all five components
  (`postgres`, `tdengine`, `rmq`, `spool`, `config_identity`) to be `BACKED_UP` with no staged
  placeholders. Partial archives are only produced with an explicit drill selection
  (`backup --drill-subset`; library `allow_partial=True`) and are rejected for production full
  restore/OTA prerequisites unless a caller explicitly passes the drill-only override
  (`--allow-partial-drill`); `verify --require-complete` rejects partial archives. Manifest also
  carries backup id, created_at, schema/cutoff metadata, source release / optional exact image IDs,
  redacted/hashed target identities, per-file length + SHA-256, restore compatibility and truthful
  limitations.

## Components in this slice

| Component | Status | Implementation |
|---|---|---|
| `postgres` | Real | `pg_dump -Fc` streamed from a disposable container into the archive; restore only into a fresh, explicitly allowed synthetic target via `pg_restore --single-transaction --exit-on-error` (no `--clean`). Verifies schema/owner/role fingerprints + per-table row counts and deterministic text-order checksums against the manifest. |
| `spool` | Real | SQLite online backup API into `:memory:` + `serialize()` (bounded, no plaintext temp file); restore via verified extraction to a fresh directory. |
| `config_identity` | Real | Bounded regular-file tree backup/restore (symlinks and special files refused); 0600 outputs. |
| `tdengine` | Staged production adapter; isolated logical component drill; owner-private staging archive | `TdengineAdapter` remains explicit `NOT_APPLICABLE` by default in full/production archives and full restore rejects TD engines. `TdengineLogicalDumpAdapter` can encrypt an already completed owner-private native dump tree (`backup --drill-subset --tdengine-dump-dir <dir> --tdengine-database <db>`) and extract only that staging payload (`restore --files-target-dir <fresh> --allow-partial-drill --tdengine-dump-only`) without executing SQL or restoring the engine. It requires the staging root/database/files to be owner-only (0700/0600, regular, single-link), a zero-byte `backup_complete.flag`, non-empty `db.sql`, bounded 64 MiB/10000 entries/depth 8, and excludes root `backup.log` and other databases. Opt-in `tests/recovery/test_tdengine_encrypted_restore_drill.py` (on an isolated host with the cached pinned image, no pull) runs the native `taosdump` dump of one synthetic database, authenticates and encrypts it through the CLI, verifies extraction matches the original bytes, and restores ONLY those extracted bytes into a separate fresh pinned container; 5 typed rows including NULL and duplicate timestamps, two child tables, tags and schema match, source stays unchanged, wrong credential/key and complete verify are rejected, and writable target staging avoids a disabled checkpoint report. The archive remains partial; temporary plaintext staging is owner-supplied and not encrypted at rest. No coordinated cutoff, multi-database guarantee, interruption/durable resume or production full restore eligibility is claimed. |
| `rmq` | Staged runtime adapter; isolated cold component drill | `RabbitMqAdapter` remains explicit `NOT_APPLICABLE`. Opt-in `tests/recovery/test_rmq_cold_backup_drill.py` proves a stopped pinned broker volume's validated native tree is streamed into an encrypted partial drill archive and restored offline as non-root into an empty owned same-node-name volume with AMQP persistent backlog verified. It does not implement production adapter registration, coordinated cutoff/drain, or full-archive completeness. |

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
- **TDengine logical staging CLI (drill-only):** prepare an owner-private 0700 directory containing `<db>/` from the pinned `taosdump` output (0600 files), then `python3 -B -m tools.recovery backup --archive <new.fxr> --key-file <key.hex> --tdengine-dump-dir <dump-root> --tdengine-database <db> --drill-subset` (no barrier fields are required for this staging-only capture); default `TdengineAdapter` remains `NOT_APPLICABLE` when the flags are absent. Extract only with `... restore --archive <file.fxr> --key-file <key.hex> --files-target-dir <new-empty-target> --allow-partial-drill --tdengine-dump-only`; it refuses an explicit PostgreSQL restore endpoint and archives containing RabbitMQ data, and does not restore a TDengine service (`engine_restored:false`). For the live opt-in drill, on the isolated VPS host with Docker and the cached pin, run from the repo root: `FACTORIX_TD_RECOVERY_DRILL=1 python3 -B -m unittest discover -s tests/recovery -p test_tdengine_encrypted_restore_drill.py -v` (default run skips it; it owns temporary internal network, named volumes and two containers and removes only exact labelled IDs).
- **Complete coordinated pause/ack/renewal is required.** Every required participant must register,
  stop new operations, acknowledge PAUSED for the current epoch/token, and renew its participant
  lease (`heartbeat`) so the acknowledgement stays fresh; the coordinator also renews its own lease. Each explicit pause acknowledgement has a unique pause id; an expired or replaced pause cannot be revived by heartbeat, and final snapshot validation requires the same pause ids that were validated at the start. This protocol proof does not yet register application runtime writers and includes no auto-renewal daemon.
  `assert_snapshot_ready(lease)` is called immediately before the snapshot and again before finish;
  it rejects missing, stale, expired or fenced leases (`FencedOut`) and missing/stale/expired
  participant acknowledgements (`BarrierError`). The CLI PostgreSQL backup requires `--barrier-dir`
  and at least one `--required-participant` (plus `--drill-subset` in this slice); long cutoffs need
  participant/coordinator heartbeats covering the whole dump duration (no daemon is started).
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
`backup` in this slice requires `--drill-subset` (TDengine/RabbitMQ are staged) and, for
PostgreSQL, `--barrier-dir` plus `--required-participant`. `restore` rejects partial archives for
production full restore/OTA prerequisites unless `--allow-partial-drill` is explicitly passed;
`verify --require-complete` rejects partial archives.
Tests: `pytest tests/recovery` (offline unit tests plus a real disposable PostgreSQL 17 container
integration test when Docker + `postgres:17-alpine` are available; the integration test skips with
an explicit reason otherwise). The integration test runner container needs read-only repo/deps
mounts plus Docker CLI and socket mounted test-only to create synthetic `fxrec-test-*` containers;
the guards only allow synthetic `fxrec-test-*` containers labelled `factorix.recovery.test=true`
with no published host ports, never live/production containers, and cleanup removes only its own
containers/network (no global prune).

## Not implemented here / remaining for full coordinated recovery

- Full coordinated TDengine export/restore, RabbitMQ runtime adapter/drain, and
  PostgreSQL/RabbitMQ/outbox saga reconciliation. The opt-in RabbitMQ cold drill is synthetic
  component evidence only, requires the locally pinned exact RabbitMQ image and cached Python
  3.12/aio-pika client deps (`FACTORIX_RMQ_RECOVERY_DRILL=1`, optional
  `FACTORIX_RMQ_RECOVERY_DEPS`), and produces only a partial archive.
- Host lifecycle/appliance integration, Rust orchestration, application-side participant hooks.
- Acquisition publisher shutdown slice (unit-tested offline only): if a flush is cancelled while a SQLite spill write is pending, the shielded write completes first; a full-spool or failed write restores the original batch order to the RAM queue instead of dropping it, while a successful write is counted and not duplicated. `ObservationPublisher.drain_and_close(timeout_s=...)` raises `AcquisitionDrainIncomplete` with safe `ram_buffered`/`inflight_flushes` counts when admitted observations remain only in RAM or an in-flight flush still owns them (after attempting final spool and closing it); a writable spool pending backlog survives reopen in a separate offline check. This is not a cooperative pause/ack/fencing participant, a cross-process drain receipt or a maintenance barrier, and SQLite failure is explicitly unsafe for backup cutoff; hard process stops (SIGKILL/timeout), startup signal windows and the absence of Docker/tini or writer-fencing proof remain not graceful-drain proof. The entrypoint signal slice below adds tested failure aggregation but does not change those limits.
- Ingestion stop admission slice (unit-tested offline only): when the worker is stopping, RabbitMQConsumer skips its handler for a delivery that waited on the semaphore and settles the distinct `ConsumeOutcome.REQUEUE_ON_STOP` by direct `nack(requeue=True)` without ack/reject or retry/DLQ counters, even with delivery headers at the app limit. `_DecodeStage._enqueue_incoming_message` checks stopping before decode/metrics/quarantine and again inside `_pending_lock` before appending or incrementing lane counters. This is a local single-process admission result only: it does not override broker/server redelivery policy, prove exactly-once delivery, close the consumer channel safely, fence PG/TD writes, or measure ready/unacked/DLQ continuity or container exit; existing admitted in-flight envelopes are unchanged and no drain receipt is created.
- Entrypoint signal/process shutdown slice (isolated Bash process fixture only): `entrypoint.sh` aggregates child exit statuses in `terminate_and_wait` (signals all owned PIDs first, waits each preserving first nonzero), propagates active writer failure from `supervise_process` (SIGTERM forwarded, repeated traps disabled, backoff sleep handled separately), stops both EDGE supervisors in `watch_role_and_supervise`, and on SIGTERM or abnormal HTTP exit stops remaining HTTPS/watcher while preserving the original HTTP exit status (embedded PG cleanup still attempted on legacy route). `tests/installation/test_entrypoint_shutdown.py` runs the exact entrypoint with `/opt/factorix` read-only snapshot and synthetic PATH stubs; it does not run Docker/tini, real uvicorn, real acquisition/ingestion/PG/broker or prove writer durability/fencing/restart timeout/hard-kill behavior. Acquisition `_run_until_stopped` unit tests cover single-cancel requested SIGTERM/INT suppression, drain exception propagation and unrequested cancellation propagation.
- RabbitMQ stop-admission drill (opt-in isolated host integration only): `tests/recovery/test_rmq_stop_admission_drill.py` (FACTORIX_RMQ_STOP_DRILL=1) uses a task-owned internal network, one pinned local RabbitMQ container/volume and one pinned Python client container with no host ports or pulls. It publishes two confirmed persistent messages to an isolated `fxtest.stop.*` topology through the real product consumer; while the first waits in its handler, stop begins, then the handler completes ACK and the second delivery waiting on the consumer semaphore is settled as REQUEUE_ON_STOP. A separate real client observes exactly one ready message (the second, redelivered=true, exact body/ID), zero retry/DLQ metrics and after ACK zero ready messages; cleanup leaves zero task-labelled containers/volumes/networks. Baseline without the stop guard fails the probe. This proves one isolated broker consumer stop/requeue fixture only: it does not run Docker/tini lifecycle, real center ingestion/PG/TDengine writes, manager fencing, high-availability policy or cold/archive recovery; it does not override server requeue policy or claim exactly-once delivery.
- Cross-component atomic restore: PostgreSQL restore and file extraction are separate guarded
  steps; there is no distributed transaction rolling back one after the other succeeds.
- This slice cannot produce a `completeness=complete` production/OTA archive because TDengine and
  RabbitMQ adapters are staged; it can only produce explicitly partial drill archives which
  restore/verification reject for production/OTA prerequisites unless drill override is explicitly
  requested.
- Long-running coordinated cutoffs need participant/coordinator heartbeats covering the whole
  dump duration (the CLI heartbeat is explicit around the snapshot, not a daemon).
- Cluster-global PostgreSQL role/password dump and restore (only logical database objects; owner
  roles must already exist in the fresh target cluster, verified by fingerprint).
- Streaming large spools beyond the in-memory snapshot bound; production key custody/rotation and
  offsite storage are operator responsibilities, not claims of this slice.
