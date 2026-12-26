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

## Integration and reporting migrations in 1.1.0

The series starts at 0031 after the 0030 outbox migration. Apply the linear chain through `0040_output_policy` with the installation migration role. The normal API role needs the resulting runtime grants. Keep both roles distinct.

- 0031–0033 introduce application credentials, forwarding consent and stable Model field identity.
- 0034–0035 add outbound deliveries and consent for Model results.
- 0036–0037 add incident transitions and delivery events.
- 0038–0039 add report snapshots, artifacts, schedules and minute-level integration counters.
- 0040 adds MQTT QoS, numeric change thresholds and encrypted baselines. Downgrade is blocked while a custom policy exists.

Check the actual head, runtime grants, startup validation and catalog round trip on each role. Run upgrade/downgrade/re-upgrade only on disposable PostgreSQL fixtures. Existing installations with a different schema cannot take the same-schema OTA route. Follow [installer qualification](../../runbooks/installer-release.md) and the documented recovery procedure before operating a persistent deployment.
