# Offline Operational History key pilot

This pilot compares one signal on an **isolated, quiescent copy** of a TDengine tenant database. The application continues to use the existing `op_*` tables. No startup flag changes the live writer. No PostgreSQL schema, registry, replica, snapshot or Managed table changes are made. The optional copy creates a sibling `op2_*` stable and subtable in the clone.

## Evidence and limits

The original writer can shift equal timestamps inside a batch, and separate batches can overwrite each other. Version 2 keeps `ts` in its original microsecond and adds a composite key `op_key` made of the zero-padded positive data epoch and the complete UID encoded as UTF-8 hex. The original UID is also stored as `NCHAR(256)`. Equal-time rows sort by epoch and UID. This deterministic order conveys no physical ordering within the same microsecond. The source sequence remains a separate column.

Legacy copy preserves **physical timestamps as found**. A previously shifted time, truncated identifier or overwritten reading cannot be inferred from this copy. Reconcile against independent original acquisition records before claiming completeness. Conflicting evidence for an identity stops the pilot. Review upstream records separately.

Each side is bounded to 10,000 retained rows and 16 MiB of serialized row evidence per signal. Reads use pages of 128. This pilot checks complete identity, tags, timestamps, values, quality, revision, sequence, epoch and record kind. It uses the typed application writer's batch transport and reads back each batch. Its full reconciliation pass is intentionally expensive. It is unsuitable for continuous ingestion.

## Before using the tool

1. Restore an independent tenant backup in a disconnected lab with the same TDengine version and microsecond precision. The verified version is 3.4.3.9. Keep a second, untouched copy for comparison and rollback. Disable all application writers, cleanup jobs, replication and operators on the lab copy. Ensure retention will not change during the test.
2. Use Python 3.12 with application dependencies. Set `FACTORIX_OFFLINE_TDENGINE_DSN` privately for the clone only. The tool ignores the application's regular DSN. Use read-only permissions for inventory and verification. Writing requires create and insert rights on the target clone. Restrict access to generated manifests, which include internal identifiers and digests.
3. Obtain the tenant UUID, signal UUID and canonical type from the copied deployment. Run from the repository root. Use `--db-prefix` only if the cloned tenant uses a custom database prefix. Allow a single copy operator. The POSIX lock excludes concurrent copy commands using this same file. A second checkout or another client can still write to the clone.

## Inventory, copy and verify

`TENANT`, `SIGNAL` and `TYPE` below are shell variables holding the reviewed identifiers and canonical type.

```bash
export PYTHONPATH="$PWD/apps/center/src:$PWD/apps/shared/src:$PWD/apps/acquisition/src:$PWD"
tool=(python3 -B tools/diagnostics/operational_v2.py --tenant "$TENANT" --signal "$SIGNAL" --type "$TYPE")
"${tool[@]}"
```

Save the result securely. An absent v2 table reports zero verified rows. The default action never creates a table. Check the source count and independently record `source_sha256`. Stop on any unexpected row, tag, schema, identity or digest.

After confirming the clone is offline, use its reviewed digest as `SOURCE_SHA256`. The copy checks this digest before writing and rechecks the source after reading back the shadow rows.

```bash
"${tool[@]}" --copy "$SOURCE_SHA256" --confirm-offline-tenant "$TENANT"
"${tool[@]}" --verify
```

For acceptance require `equal=true`, identical source and target SHA-256 and matching row counts. Verification returns status 3 for a partial or absent copy. Status 2 indicates refusal or failure. A timeout can occur after writes have committed. Rerun inventory first. Only retry with the same reviewed source digest and a consistent partial target. Identical rows are skipped. Existing conflicts stop the copy. The tool has no delete, promotion or reverse-copy command.

## Reader checks and rollback

The isolated tests in `apps/center/tests/integration/tdengine/test_operational_v2.py` use a private tenant and the existing guarded integration-test environment. They check the Data API history service and Historian row reader with an explicit `OfflineOperationalV2` client. The identity lookup for Data API uses a synthetic grant fixture. The TDengine queries use the real WebSocket driver. Reproduce on a disposable test server only.

- Compare 2 and 100 simultaneous UIDs at the final microsecond of a minute, plus a genuine reading in the next microsecond. In-order, reversed, split and lost-response batches must return 3 and 101 exact rows respectively. Require identical paged and complete results in both readers and the correct minute counts.
- Check replay, mismatched duplicate rejection, epoch isolation, the maximum UID length, and a second verification after a database restart. Check each canonical storage type on a small independent clone.
- Return to ordinary v1 reads by closing the pilot and using the standard application client. Verify the original counts and digest against the independent source. No live write route was changed. Keep the v2 clone for investigation until verification is complete. Any shadow-only reading stays on that clone.
- Do not switch a production deployment using this tool. A later cutover requires coordinated writer fencing, proof across all readers and backfill, retention and reset behavior, registry reconciliation, a production-size migration window and tested recovery of any post-cutover writes. Reverting a flag alone cannot preserve v2-only readings.
