# Edge to Center catalog replication, durable inbox/outbox and backfill

How an Edge sends recorded history to its Center and how the Center accepts it: pairing, heartbeat, catalog sync, batch ingest, acknowledgements, epoch changes and backfill.

## What it owns

- The sender cycle and its lease and backoff behaviour.
- Batch packing, contiguous range advancement and checkpoint reconciliation.
- The replication HTTP surface on both sides.

## Entry points

- [apps/center/src/factorix/application/replication/delivery.py](../../../apps/center/src/factorix/application/replication/delivery.py)
- [apps/center/src/factorix/application/replication/capture.py](../../../apps/center/src/factorix/application/replication/capture.py)
- [apps/center/src/factorix/application/replication/catalog_export.py](../../../apps/center/src/factorix/application/replication/catalog_export.py)
- [apps/center/src/factorix/application/replication/catalog_import.py](../../../apps/center/src/factorix/application/replication/catalog_import.py)
- [apps/center/src/factorix/application/replication/mounts.py](../../../apps/center/src/factorix/application/replication/mounts.py)
- [apps/center/src/factorix/application/replication/policy.py](../../../apps/center/src/factorix/application/replication/policy.py)
- [apps/center/src/factorix/transport/http/routers/replication.py](../../../apps/center/src/factorix/transport/http/routers/replication.py)

## Where the data lives

- Pending ranges, checkpoints and backfill jobs are persisted so a restart resumes rather than restarts.
- Applied checkpoints are reported back to the Center and reconciled on a timer.

## How to verify

- [apps/center/tests/unit/replication/test_sync_engine_and_ack.py](../../../apps/center/tests/unit/replication/test_sync_engine_and_ack.py)
- [apps/center/tests/unit/replication/test_catalog_and_mounts.py](../../../apps/center/tests/unit/replication/test_catalog_and_mounts.py)
- [apps/center/tests/unit/replication/test_catalog_import_batches.py](../../../apps/center/tests/unit/replication/test_catalog_import_batches.py)
- [apps/center/tests/unit/replication/test_backfill_recorded_fidelity.py](../../../apps/center/tests/unit/replication/test_backfill_recorded_fidelity.py)
- [apps/center/tests/unit/replication/test_backfill_selectors.py](../../../apps/center/tests/unit/replication/test_backfill_selectors.py)
- [apps/center/tests/unit/replication/test_edge_review_regressions.py](../../../apps/center/tests/unit/replication/test_edge_review_regressions.py)
- [apps/center/tests/unit/replication/test_center_adapters.py](../../../apps/center/tests/unit/replication/test_center_adapters.py)
- [apps/center/tests/integration/test_edge_review_integration.py](../../../apps/center/tests/integration/test_edge_review_integration.py)

## Related flows

- `edge-reconnect` — Edge reconnects to Center: leases, backoff, and dual acknowledgement

## Invariants that hold here

- `replication-contiguous-ack` — Edge acknowledges only contiguous applied history

A batch acknowledgement must cover every sent event once. Check HTTP success, batch identity, stream, generation, sequence, event key and recognized status before changing checkpoints. A received event is not yet proof of application. Edge backfill previews scope acknowledged event times to the active epoch and requested half-open interval. A gap estimate counts overlapping groups and is not an exact lost-sample count.

## Gotchas

- Acknowledgement covers only a contiguous applied prefix; a hole keeps the range open.
- Epoch transitions must be flushed in order, otherwise the Center rejects the batch as stale.
- Backoff is capped, so an unreachable Center does not turn into a hot retry loop.

## Scheduling and backlog

The application leader owns independent tasks for sender, materializer, catalog, backfill, capture recovery and checkpoint reconciliation. Each cycle has a fresh session and bounded work. The sender and materializer poll at 250 ms minimum idle spacing, not a fixed five-second health tick. Sender claims are serialized in PostgreSQL and committed before network I/O. Oldest and newest bounded windows per stream prevent the newest tail alone from dominating, and only equivalent live identities can supersede one another. Superseded live rows are not applied history coverage. History remains a separate FIFO lane. The receiver accepts payloads at most 256 KiB per event and no more than 500 events per batch. Invalid events have explicit terminal rejection; pending bytes decrease only for actual terminal state transitions. Capture intents and outbox insertion use batch operations, and sequence ranges are reserved per stream under the durable capture transaction.

Fleet freshness uses active, permitted signals and the canonical evaluator. Source Good is distinct from usable fresh and delayed. Pending age and backlog determine catch-up; a heartbeat or one successful apply does not prove the fleet caught up.

Verification: existing offline Python tests and browser acceptance must be repeated for the exact deployed revision; the scheduling change itself is not proof of end-to-end latency or new throughput capability.

## Catalog and latest reads

Center merges local and accessible mirrors while retaining mapped identifiers and origin attribution. Mirrored live subscriptions validate the requested signal scope; committed updates publish compact latest IDs and are resolved against current permitted rows. Replication link, pending age, and source freshness are separate diagnostics. Snapshot latency percentiles are not a sustained end-to-end SLO measurement. Unknown backfill coverage is not zero, and LATEST is not retained history.

## Independent heartbeat and receipt polling

The leader runs heartbeat and receipt polling independently of the health sweep and send cycle. Heartbeat uses bounded pending stream heads and the durable byte counter; exact pending/quarantined counts are optional and may be unknown. Receipt updates only account for actually transitioned rows. Manual synchronization retains both operations. Runtime performance requires separate measurement.

Catalog activation rejects stale revisions, inconsistent staged manifests and reuse of permanently retired scoped identities, including referenced parent and relation endpoints. The PostgreSQL materializer sends ordered latest/capability updates in bounded batches before acknowledging live inbox rows; receipt polling reserves oldest and newest bounded per-stream work. Unit bursts are contract evidence, not measured live SLO.

## Live and durable transaction boundaries

The Live notification reader can spend one unused interval on a second immediate read after idle.
Sustained starts remain bounded at one per interval after the initial pair. No reads run in parallel
within this worker. The keyed reader reloads trust, policy, ancestors and epoch. Its SQL already
selects each resource, so it skips the two whole-catalog source maps. The sender still builds both
maps for session validation, snapshot coverage and the authorization check before transmission.
This pacing is independent of durable delivery and does not change WSS credit or OT polling.

The Edge Live sender wakes on committed samples while both item and byte credit remain and the negotiated frame window has room. When the window is full it waits for the peer or the existing timeout. Only a terminal acknowledgement retires a frame. A socket message takes priority over a simultaneous wake. See the spare-credit, credit-stall and simultaneous-wake cases in `apps/center/tests/unit/replication/test_live_sender.py`.

The authenticated Live route uses WSS on the pinned TLS listener. Snapshot activation and durable policy, catalog, trust and epoch mutations serialize per Center tenant and origin installation. Ordinary Live frames do not take that advisory lock. Lock the fleet before the credential, then validate the catalog, policy, source mapping and origin epoch in the same transaction as Latest. The first epoch has an explicit row before writes so a concurrent reset either fences the earlier commit or rejects the stale frame. A committed Live ACK never advances durable history coverage.

The materializer rechecks access per origin. A denied record is not applied; prior accepted history is not erased. A transport change suppresses legacy Latest, not durable history. A successful TDengine write and a PostgreSQL commit are separate events: retry uses the original event identity.

## Credential rotation recovery

Rotation preserves the current export scope, machine scopes, transport and pause/security flags. The old credential may receive its own pending replacement only within the overlap. Edge first commits the encrypted replacement as `DELIVERED`. A later heartbeat confirms with that persisted credential. Center retires only the matching predecessor; if the response is lost, repeating confirmation with the same active credential is safe. Expiry never renews an old key. If the replacement did not reach Edge before expiry, use the authorized pairing/recovery procedure instead of changing trust rows manually.

Regression coverage: `test_edge_review_integration.py` exercises PostgreSQL races, rotation rollback and the lost-confirmation case with a simulated network response. The WSS TLS integration tests cover the actual pinned transport; neither type of test establishes production throughput.

## Center-managed mirror recordings

A Center Managed binding uses the mapped canonical source (`sig:<uuid>` or `mod:<uuid>:<field>`), with local-only foreign keys left null and the server-resolved origin recorded in policy metadata. Local bindings retain their normal foreign keys. WSS writes that actually change the committed Latest version stage recording state and outbox in the same PostgreSQL transaction. Repeated versions do not stage new rows. Managed storage policy still determines ON_CHANGE and INTERVAL recording. A local Center managed recording is a history of received observations, not every measurement at Edge.

Historian Recorded mode distinguishes replicated Edge histories from local Center Managed targets. A unique authorized local target may supply Recorded for a LATEST-only mirror; multiple targets require an explicit physical table and column. Revocation denies access to mirror-bound physical tokens. Raw and reconstructed representations are not silently replaced by managed rows.

The Storage hierarchy picker uses a bounded leaf selection, filtered before pagination, with an explicit truncation flag and path context. The Signals catalog uses the same exact tenant/origin identity requirements for mirrored paging and counts. Strict two-origin summary preview and sampled model runtime use the same canonical freshness and source authorization rules.

## Catalog changes during service

Scope and revision are origin-specific. Reconcile a replacement snapshot as a unit. A missing resource in the new visible set must not leave active descendants from the previous view. A partial sharing scope can suppress published dashboard and storage inventory to avoid exposing references outside scope. Recheck current authorization when serving retained history, Stored discovery or saved exports. The [distributed acceptance procedure](../../runbooks/edge-center-acceptance.md) separates these checks from transport recovery.

The background leader reconciles a scoped snapshot once per active Edge trust before its normal incremental cycle. The same business revision can have incomplete derived relations after an upgrade. Record the leader baseline only after an applied acknowledgement and local commit. Back off failed attempts up to 60 seconds. Signal and connection changes also require a scoped snapshot because COLLECTED_VIA links depend on both endpoints. Paused or security-suspended peers must not push a catalog.

A model delta keeps its origin and authoritative resource binding. A detached model must clear the previous mapped resource. Reject out-of-scope deltas and revalidate the catalog before using a field in a dashboard or report. For restoration after an interruption, require fresh evidence for the current epoch. Old observations cannot establish a new recovery.

## Transaction ordering under concurrent Live and history

- On Center, Live authorization and heartbeat access the fleet row before trust. After the TDengine wait, the history materializer reserves that origin's fleet row for its progress update, then rechecks trust and scope. Snapshot activation reserves the same fleet row before modifying the projection. Retain per-origin advisory serialization for permission changes. A peer lock alone cannot serialize Live readers.
- On Edge, both capture implementations reserve the trust row before allocating stream sequence numbers. Immediate delivery and receipt polling adjust pending bytes before checkpoint advancement in the same transaction, based only on guarded transitions.
- For an acceptance run sample pg_stat_database.deadlocks at both boundaries on all three databases. Check deltas, blocked sessions, terminal checkpoint progress and queue depth. Group incidents by affected relations without saving connection details or SQL parameters. An increasing counter with healthy status warrants investigation.

## Ownership and recovery

Use [the acceptance runbook](../../runbooks/edge-center-acceptance.md) for deployment and measurement. Backfill uses a tenant request key, an immutable source selection for paging and a private scheduling marker for locally created jobs. A job may finish producing records while deliveries remain pending. Check retained gaps, quarantine and the applied ledger independently. The browser stream and inter-installation transport are different connections.

## Replay and applied evidence

The immutable identity check covers origin tenant, source kind and identifier, epoch and canonical content. Verify sequence ownership before returning a duplicate receipt. The applied checkpoint excludes fenced rows. A future epoch waits for its transition. Equal or older transitions leave the accepted cutoff and reason intact. See delivery.py and test_center_epoch_backfill.py.

Center preview in backfill_preview.py resolves current grants through read_access.py. Keep coverage separate from aggregate source capabilities and local retention. Read the current stream and epoch within the selected half-open range. A recorded model field requires matching applied evidence. Check terminal state on cancellation and stale progress.

The live apply path reuses ancestor paths only inside the frame's locked catalog. Signal pages select the latest valid COLLECTED_VIA relation with a deterministic tie break inside tenant and installation scope. Inspect test_center_performance_contracts.py before changing these queries.

## Center notifications for mirrored signals

Live apply and history materialization commit the mapped signal IDs with the v2 replica flag. The listener coalesces by tenant and reader. Read the current grants through the replica adapter for every batch. Do not enqueue these IDs into the Edge sender, infer access from a notification, or fall back to local values when a mirror is inaccessible. Keep the passive listener subscription filter, local cache updates, and legacy v2 path. Verify with tests/contracts/test_notify_payloads.py and tests/unit/test_listener_reliability.py under apps/center, then compare both Edge sources in the Center Signals screen.
