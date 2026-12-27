# Check Center recordings before considering LEGACY transport

Run this read-only check for **each affected Center tenant**. It identifies recording bindings whose behavior may change if an operator replaces the WSS Live path with LEGACY. It cannot switch a peer, edit a binding or downgrade a database. The application has no supported reverse cutover. Migration 0028 still refuses to drop the transport field while any peer anywhere in the database uses a non-LEGACY transport.

## Run in the Center application environment

Use the installed Python environment with the normal Center database configuration. The command uses `FACTORIX_DATABASE_URL`, its `_FILE` form, or the supported `FACTORIX_DATABASE_*` components. Use a dedicated read-only database role with complete catalog visibility. Keep credentials out of command arguments and diagnostic logs. The required tables are `installation_profile`, `tenants`, `peer_trust`, `replica_identity_map`, `storage_objects` and `storage_bindings`.

```sh
python -m factorix.application.replication.legacy_preflight --tenant-id "$TENANT_ID"
```

Supply an existing tenant UUID. The command opens one read-only, repeatable-read transaction on Center. The output contains one JSON object per line. Each `binding` identifies the binding UUID, verified source installation if available, target database, table, column, mode and reasons. Protect these operational identifiers. Only a final `summary` and the matching process exit code constitute a completed check. A broken connection or interrupted command can leave a partial list.

| Exit | Final status | Action |
|---|---|---|
| 0 | `NO_BLOCKER_FOUND` | No listed recording risk for this tenant and no database-wide transport pin at this snapshot. Continue the independent compatibility and recovery review. |
| 1 | `BLOCKED` | Retain the current transport. Review each affected binding and the `schema_transport_pinned` flag. The flag covers all tenants without disclosing another tenant's identifiers. |
| 2 | `UNAVAILABLE` or argument error | Stop. Check that the installation is Center, the tenant exists, the schema is current and the role has complete read access. Filtered catalog visibility, timeouts and connection errors cannot establish safety. |

Treat any other exit code, missing summary or disagreement between the summary and exit status as inconclusive. Do not change peer transport records manually to clear a pin.

## Interpret the findings

| Reason | What can change |
|---|---|
| `LEGACY_MISSES_QUALITY_CHANGES` | A constant value can change from GOOD to BAD and back. Legacy value comparison may omit the transitions. |
| `LEGACY_SKIPS_INTERVAL` | The legacy signal hook does not implement the interval schedule. |
| `LEGACY_SKIPS_EVERY_ACQUISITION` | The legacy signal hook does not write each acquisition. |
| `LEGACY_SKIPS_MODEL_FIELDS` | The legacy signal hook skips model field recording. |
| `REPLICA_OWNER_UNVERIFIED` | A source reference is missing or does not match the replica identity map. Verify the binding owner before proceeding. |
| `MODE_UNVERIFIED` | The mode is outside the recognized set. Verify it using a compatible application version. |

Active and paused mirror bindings are included even when a parent storage object is inactive. Paused targets may resume later. Unresolved references without a local source are included conservatively. A finding identifies risk. Investigate actual historical coverage separately. A clean result does not certify transport compatibility, restore readiness, historical coverage, or safe changes to any other tenant. Repeat the inventory after catalog or peer changes. See [runtime and compatibility decisions](industrial-runtime.md).
