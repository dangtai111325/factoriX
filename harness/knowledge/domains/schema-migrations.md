# PostgreSQL schema history (Alembic)

The PostgreSQL schema history: one linear Alembic chain applied by the container entrypoint before the application starts.

## What it owns

- The revision files and the environment that binds metadata.
- Additive changes for domains added over time, including the read-only explorer role and the catalog revision allocator.

## Entry points

- [apps/center/migrations/env.py](../../../apps/center/migrations/env.py)

## Where the data lives

- Schema version is tracked in the database by Alembic itself.
- There is no automatic downgrade; rollback is a restore.

## How to verify

- [apps/center/tests/unit/test_dm2_migration.py](../../../apps/center/tests/unit/test_dm2_migration.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Invariants that hold here

- `single-alembic-head` — The schema has one linear, additive revision chain

## Gotchas

- Revisions must stay linear. A second head makes the deploy ambiguous.
- Migrations run from the entrypoint before the app serves, so a slow migration is downtime and a failed one stops the container from starting.
- Never edit a revision that has shipped; add a new one.
