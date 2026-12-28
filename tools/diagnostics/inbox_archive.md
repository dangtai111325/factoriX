# Center inbox maintenance

`replication_storage.sql` measures the database and provides a conservative review list. The optional `inbox_archive.py` utility moves only proven historical signal payloads to private cold storage. It leaves the original receipt, identity, hash, ACK state, source, generation and sequence in PostgreSQL. No app startup or scheduled job runs this tool. It requires POSIX, Python 3.12 and the application's asyncpg version.

## Decide whether to run it

1. Measure the free space for both the database and the archive. Account for WAL, temporary files and the old row versions left by PostgreSQL updates. The immediate disk requirement can **increase**. Compare successive relation and WAL measurements at similar traffic rates. A reduction in payload bytes does not establish a reduction in filesystem usage.
2. Define required retention, maximum supported restore age including recovery time, and maximum disconnection including reconciliation. The effective window in whole UTC days is `max(retention, restore + offline)`. No window is chosen automatically. Use a longer interval when policy requires it. Preserve cold archives for as long as any backup of the ledger can reference them.
3. Restore a consistent backup of Center, checkpoints, replica history, TDengine, configuration and keys in isolation first. Check replay after a missed acknowledgment and confirm backfill coverage. A duplicate APPLIED receipt cannot rebuild lost checkpoints or missing history. Treat missing evidence as unknown.
4. Use a dedicated maintenance login in the target database. It needs SELECT on installation_profile, replication_inbox, replication_checkpoints, replica_identity_map, replica_history_records, replication_gap_ranges, replication_epoch_transitions, replication_capture_intents and replication_backfill_jobs. Only the column `replication_inbox.payload_json` needs UPDATE for changing operations. Never grant these privileges to the normal app for this procedure. The utility refuses broad inbox write rights, superusers and role administrators. Supply the private connection string through `FACTORIX_MAINTENANCE_DSN` in a protected operator environment. Never put it in arguments, logs or Git.
5. Use a private, encrypted, durable filesystem outside the app, with an operator-owned directory of mode 0700. Archives contain sensitive original values. Gzip is compression only. The SHA-256 digest verifies integrity against an independently stored value. Protect both the archive and the external digest against replacement.

## Review one page

Use the same parameters in each phase. The shell variables below stand for your reviewed identifiers and policy. Choose one stream, either `signal_operational` or `signal_recorded`. Start with a small page and use the last returned `next_after` as the exclusive lower sequence for the next one. An empty eligible set can still have a next page.

```bash
tool=(python3 -B tools/diagnostics/inbox_archive.py)
page=(--center "$CENTER" --tenant "$TENANT" --peer "$EDGE" --stream "$STREAM"
      --generation "$GENERATION" --after "$AFTER" --limit 100
      --retention-days "$KEEP" --restore-days "$RESTORE" --offline-days "$OFFLINE")
"${tool[@]}" preview "${page[@]}"
```

Preview and archive use read-only transactions. If the tenant has an unresolved gap, pending capture, unsettled epoch or unfinished backfill, the operation stops. Each candidate needs contiguous receipt and applied checkpoints, an exact mapped historical row, an original hash that still verifies, TD confirmation, consistent timestamps and no lease, retry or reason code. Payloads outside 128–65,536 bytes, model and latest-state streams are excluded. A JSONB numeric normalization that changes the wire hash skips the record. No rewrite of the wire hash is allowed.

## Archive, verify and restore

Schedule exclusive offline maintenance before any write. Stop Center writers, backfill and peer changes and verify quiescence. The `--offline` switch is the operator's confirmation. The advisory lock only excludes concurrent archive operators. Use a fresh absolute filename for every page.

```bash
"${tool[@]}" archive "${page[@]}" --file "$FILE"
```

If eligible rows exist, the program creates a file with exclusive creation, syncs it and its directory and verifies a readback. Preserve the printed digest independently. Copy the file to independent storage, verify the copy and rehearse restoration on an isolated copy of this exact database before changing the original. Rerun preview after any interruption. A changed candidate page, missing permission, wrong digest or changed metadata stops the operation.

```bash
"${tool[@]}" compact "${page[@]}" --file "$FILE" --sha256 "$DIGEST" --offline
```

Each page is one serializable transaction of at most 250 rows. Check the reported count, replica history, ACKs, backlog and storage before advancing. Stop if any check fails. A disconnect during commit leaves the outcome uncertain. Inspect the ledger for the exact archive digest and verify the original row IDs before retrying. A timeout or a partial filesystem artifact is never proof of a completed page.

To undo one committed page, use the original file, digest and parameters while writers remain stopped. A missing row, changed ledger or different marker rolls back the entire page. Retain the file after restoration.

```bash
"${tool[@]}" restore "${page[@]}" --file "$FILE" --sha256 "$DIGEST" --offline
```

Resume writers only after reconciling receipt identity, history and checkpoints. Check fresh delivery and duplicate replay. Do not run a table rewrite as part of this procedure.
