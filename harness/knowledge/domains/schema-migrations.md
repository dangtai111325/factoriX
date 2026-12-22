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

## Distributed installation upgrade

Follow the linear chain through [0028](../../../apps/center/migrations/versions/0028_peer_live_transport.py),
[0029](../../../apps/center/migrations/versions/0029_signal_raw_policy.py) and
[0030](../../../apps/center/migrations/versions/0030_outbox_dispatch.py). Verify the chosen peer transport
independently of the schema. Raw inheritance defaults to enabled. A disabled signal blocks downgrade across
0029. The 0030 partial indexes support expiring IN_FLIGHT leases and RECEIPTED polling. Budget time and disk
for building both indexes on large existing outboxes. Check the baseline with
[distribution contracts](../../../tests/distribution/test_distribution_contracts.py) before packaging.
