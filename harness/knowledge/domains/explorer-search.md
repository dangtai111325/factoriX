# PostgreSQL explorer and global search

Read-only access to the installation's PostgreSQL metadata for operators, plus global search across the catalog.

## What it owns

- Schema discovery, table and view catalog, column and index detail, and bounded previews.
- The read-only role gate that refuses writes.
- Global search across entities.

## Entry points

- [apps/center/src/factorix/modules/postgres_explorer.py](../../../apps/center/src/factorix/modules/postgres_explorer.py)
- [apps/center/src/factorix/transport/http/routers/search.py](../../../apps/center/src/factorix/transport/http/routers/search.py)

## Where the data lives

- Nothing is stored here; queries run against the live metadata with a dedicated read-only role.
- Previews are bounded so a large table cannot be dumped by accident.

## How to verify

- [apps/center/tests/unit/test_postgres_explorer.py](../../../apps/center/tests/unit/test_postgres_explorer.py)
- [apps/center/tests/unit/test_pg_explorer_read_only.py](../../../apps/center/tests/unit/test_pg_explorer_read_only.py)
- [apps/center/tests/unit/test_pg_explorer_role.py](../../../apps/center/tests/unit/test_pg_explorer_role.py)
- [apps/center/tests/integration/test_pg_explorer_role.py](../../../apps/center/tests/integration/test_pg_explorer_role.py)
- [apps/center/tests/unit/test_gate.py](../../../apps/center/tests/unit/test_gate.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Gotchas

- The read-only role is the enforcement point, not the UI.
- System schemas are excluded by allowlist; a new tenant table must not require a code change to appear.
