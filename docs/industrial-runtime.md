# Industrial runtime and compatibility decisions

Use this with the [technical reference](README.md), [operator wiki](../wiki/README.md) and [delivery rules](../harness/rules/industrial-delivery.md). It describes the source branch. An installed release can lag this branch. Verify the image ID and application build before assuming a feature is present.

## Ownership and data flow

```text
configured read-only job -> acquisition -> memory admission / persistent spool
                                        -> confirmed AMQP delivery -> ingestion
ingestion -> current state + operational and managed history
Edge -> scoped catalog, live and historical streams -> Center inbox -> apply / gap / quarantine
verified source + revision -> model evaluation -> published state and history
authorized readers -> dashboard / alarms / reporting / Data API
eligible event or snapshot -> durable delivery -> HTTPS or MQTT -> independent receiver
```

The arrows describe ownership and recovery boundaries. They do not imply a single atomic write across stores. Deployments and their roles are discovered from configuration and current permissions. A source is identified by origin, object and field identity, generation and applicable revision. A name, machine type, display order, site count or network alias is never sufficient. Commissioning and automation must not depend on a particular simulator.

### Connections, jobs and admission

- Use the same address, parsing, timeout and transport policy for commissioning and collection. Test only the requested scope. MQTT exact topics use an index while wildcard matching remains separate. Bound byte previews and disclose omissions. Check SQL projections and source timestamps before admitting readings.
- For the supported [OPC UA profile](../wiki/opc-ua.md), verify both application identities, host, time and pinned certificate. A connection test, subscription keepalive and a valid reading are distinct observations. The protected profile uses anonymous user identity. Never downgrade after a failed identity check.
- Submit a group of jobs with one request identity. Recover an uncertain outcome using that identity before repeating an action. Validate field mapping and the tenant generation again on reuse.
- Admission shares one deadline across a batch. A missing, repeated or unexpected confirmation is an unknown outcome. Keep the same UID for recovery. A broker rejection slows the affected lane, followed by a bounded probe. The replay task owns disk backlog during normal background replay. Do not infer that a confirm means a downstream row has committed.
- In the acquisition heartbeat, `queues_json.publisher.spool_oldest_pending_age_s` measures seconds since the oldest pending row entered SQLite. A null age means the spool is empty or its timestamp cannot be verified. Check the pending count as well. The heartbeat reads an in-memory timestamp maintained on committed writes and acknowledgements. RAM and broker head ages are separate measurements.
- Bound SQLite allocation and account for retained WAL, in-flight work and replay payload bytes. A RAM-only reading remains vulnerable to abrupt power loss. On graceful shutdown stop admission, drain under a common deadline, preserve unresolved disk work and report unsettled items. Verify external process timeouts independently.

### Storage and replication

- Keep schema head `0040_output_policy`. No new DDL or modification of an applied migration is required. A composite time and UID history layout remains an offline pilot. It requires independent copy verification, late-arrival reconciliation and rollback tests before any production cutover.
- Live state coalesces by identity. Reconnect and resynchronization do not recover every historical sample. Negotiate capabilities before extending frames. Match acknowledgements to their session and retain ordering and epoch checks. Poll pending rows independently of cumulative checkpoints.
- An Edge gap list and a Center's local list are different scopes. Use the correct source, exact counts and cursor to inspect further pages. A received sequence is not proof of a contiguous applied history. Consumers must keep the gap visible until reconciliation.
- Check permission at capture and at the point of use. Materialization decisions must remain within the transaction that persists them. On leadership session loss, stop background writes until the lock has been obtained again. Alert receipt is distinct from acknowledgement and from condition clearance.
- Inbox diagnosis is read-only by default. The offline archival utility requires explicit eligibility, coverage and hold checks, archive verification and an authorized apply step. Preserve metadata and hashes. Test restoration before retention. Smaller logical rows are not evidence of reclaimed filesystem space.
- Bound serial scans, aggregate windows and export pages. Preserve timestamp ties. Report observed, good, contributing and excluded counts separately. Never derive an endpoint from an average or infer time coverage from sample counts alone. Freeze time bounds when comparing pages. Keep sampling and display time zones distinct, especially over shift boundaries.

#### Scope and compatibility of pending data

- An active Edge may attach `axes.sync_health.signal_history_gaps` to its heartbeat. Only the group count, unresolved count and current policy revision travel. Eligibility follows current sharing rules for active operational and recorded signals. Reports exclude model fields, inactive signals, unrelated peers and nonlocal origins. Paused senders, absent policy, no authorized history and more than 1,000 candidate groups omit the report. Use the local list for detailed reconciliation. A count never closes a gap. Center hides stale, revoked or mismatched reports.
- For the same epoch, the alarm owner orders received evidence by receipt time, source sequence (missing sorts as −1), then event UID. Ordering precedes the batch limit. The runtime retains the last sequence across idle evaluations and worker replacement. A pre-upgrade scalar has no recoverable sequence. A source without sequence uses the UID to break ties.
- The private PostgreSQL alarm queue reads scalar values and the version 1 JSON object with `version`, `sequence` and `value`. This change does not modify the published alarm payload, event UID or migration head. Run only one version of the queue consumer at once. Before reverting to a scalar-only consumer, pause acquisition, wait for the current evaluator to drain the queue and check `SELECT count(*) FROM alarm_pending_samples` after writers stop. If the count is nonzero or unavailable, keep the current consumer and investigate. Do not delete pending evidence to enable a downgrade.

### Reading and exporting history

Replica history verifies the original half-open time window independently of the visible page. Historian and Center backfill preview check the history journal against APPLIED receipts by both tenants, origin, mapped source, epoch, stream, event key and stored hash. Evidence is grouped by stream generation. The check reads at most 5,001 eligible journal rows. More than 5,000 means the receipt check cannot cover the request within the synchronous history budget. Narrow the time range. The original signal journal bounds remain available.

For model fields, Recorded checks the declared logical path before using a physical column alias. Snapshots require the authorized path to be present, including explicit null. Receipt counts include non-GOOD events. A recorded model row without a matching field receipt is omitted, even when a physical column has the same name as the requested field. This also applies to unavailable or archived receipts. Snapshot fields use the original logical body. A model-wide incident cannot identify the affected field. Consult Sync Health for unresolved incidents. Neither a matching observation nor an empty on-change window proves a continuous series. Recorded history can have both scalar and typed JSON bindings. Read both with a shared cursor, including timestamp ties. For mixed types, a bounded raw result preserves evidence that cannot be aggregated without omitting values.

The closed v1 history aggregate response remains valid. The separate read operation `POST /api/integration/v1/history/aggregate/details` uses the same permission, admission limits, snapshot checks and request. Its additional fields distinguish quality rejection from actual contribution to a strict result. A good sample in an incomplete bucket contributes nothing to the null result. See the [operator guide](../wiki/tich-hop-du-lieu.md).

For an unrecorded model field, verify recent snapshots against evaluation receipts with the same tenant, model ID, schema revision, epoch, time and digest. Resolve units from the model when declared. A missing receipt cannot establish GOOD. Keep the latest state separate from this limited ring. A malformed or oversized snapshot body cannot be represented by a partial JSON prefix. The TD copy stores an empty object with a diagnostic. Migration stops before an incompatible chunk and retains a precise resume cursor. See the [technical reference](README.md) for storage bounds.

Export processes forward pages within the HTTP request, including retry. A 202 response can contain an already completed job. The worker limits rows and encoded bytes and builds a complete database artifact. It does not continue as a detached queue after the response. Cancel in the browser aborts the request. When the server observes the disconnect before transaction completion, stop the export worker and roll back unfinished work. A late abort cannot undo a commit. Check Exports before running it again. Only the requesting actor can cancel an eligible pending or running row, subject to source visibility and expiry. Completed jobs cannot be changed to cancelled. Retry creates a new job for the current authorized user.

### Model identity and units

Ordinary [Data Models](../wiki/data-models.md) support user-defined mappings. Preview the copied references, keep unresolved mappings paused and check revision, pause and dependency changes at publish time. Schema previews describe field structure and number representation. They do not grant access to data or certify physical units.

The optional strict summary uses 2–16 independent origins. Require aligned engineering units, GOOD inputs, maximum age 5 s and maximum skew 2 s. An incomplete set must not masquerade as a complete ratio. Use the same declared units throughout a summary. Unit strings alone cannot establish dimensional correctness.

**Decision for the 0040 field index.** Migration 0033 can leave an explicit unit empty or hard-code one on a generated ratio. Resolve the three owned top-level units against the matching model definition and revision via [model_field_units.py](../apps/center/src/factorix/modules/model_field_units.py). Keep point IDs and signatures stable. Respect replica-owned metadata and refresh stale catalogs. Serve applications through scoped readers. A direct SQL read of the underlying historical index can still return a different unit. A future migration must rebuild and validate the index without changing identities, compare replica and local results, report dependent grants and provide a restore path. Measure page and whole-catalog costs separately.

### Delivery and operator experience

- [Output v1](output-v1.md) specifies identifiers, signatures, numeric precision, retry and replay. Synthetic preview is offline. Send test is an intentional network operation. Recheck destination, revision, egress and source permissions at delivery. Test success is separate from live delivery. Filter retained attempts before paging. A revoked destination remains auditable.
- Retry a transient failure within the bounded policy. A new snapshot after exhausted eligible change delivery can carry the same sample with a different event ID. Snapshot replacement must preserve broker backoff. Separate transport acceptance from business completion and deduplicate on both event and business identity at the receiver.
- [Studio](dashboard-operator.md) and the [chart reference](dashboard-chart-reference.md) describe source selection, grid and canvas editing, transformations, time windows, fidelity, missing states, limits and interpretation. Raw history and bucketed summaries have different semantics. Do not combine previous-window data with the current reduction. Mark insufficient coverage and reject invalid pairs instead of silently substituting a constant or a different timestamp. A process drawing is a monitoring aid, not an interlock.
- Keep the common console accessible with absent or duplicated names, no data, small displays, disabled controls and loss of a source. Distinguish audit actor, acknowledged items, stale metadata and unreachable collectors. A diagnostic export must disclose count, scope and truncation.

## Console state and read retries

The response models for sync progress, gaps and quarantine are the source for `apps/web/src/features/edge/syncResponses.generated.ts`. After changing a response, run `PYTHONPATH=apps/center/src:apps/shared/src python -B apps/center/tests/contracts/test_sync_types.py --write` from the repository root with the Center dependencies installed. Review the diff and run the contract and web suites. The Python contract job fails on stale types. Older pages may omit fields explicitly listed by the compatibility layer in `features/edge/types.ts`. Missing totals stay unknown.


The model catalog separates a first visit, a filtered list and a failed read. The wizard adapts its columns to available space and keeps the same draft across steps. Strict summaries retain their one-second interval and only offer additional confirmed origins within the configured limit. Dashboard import distinguishes static drawings from linked panels. Raw CSV covers returned samples, including quality flags. The selected time range alone does not establish coverage.

The main synchronization reader cancels obsolete reads and bounds each status, progress, backfill list or policy read to 15 seconds. Retrying these reads does not replay a write. Presentation changes do not extend login lifetime, grant permissions or migrate saved models. The offline extractor sets file modes from its fixed executable list under a private package root, independently of the invoking shell's file creation mask.

## Operability, verification and downgrade

1. Check both enabled HTTP listeners and the freshness of broker and worker observations. A missing metric is unknown. Use the authenticated health view and the package inventory to match the expected source, image, installation role and schema. Observe progress in addition to liveness.
2. Preserve a known-good image and the prior application configuration. Test component backups with fail-closed exit handling, verify the correct installation and rotate verified generations only. A coordinated test with synthetic writers does not authorize a production restore. Confirm access to decryption keys separately from archive integrity.
3. A Manager operation requires a matching ID and action-specific result. Stop and restart check the application exit state after Docker returns. If the application still runs or its state cannot be inspected, preserve the data services. If it has exited unsuccessfully, Manager records RECOVERY_REQUIRED. Investigate logs, use Start to recover and verify both live and replay queues before proceeding. Cancellation belongs to the same operation. Preserve replaced Agent files until the new process has polled successfully. An isolated direct build does not authorize a managed update or publication.
4. Run the [read-only binding check](legacy-preflight.md) when evaluating LEGACY compatibility. Before restoring older code, inventory strict models with more than two origins, dashboard revisions using new symbols, coordinates and chart options, pending outbound messages and consumer support for exact large integers. Restore compatible definitions through supported workflows first. Preserve recordings and recheck scope. Database schema compatibility alone does not guarantee document compatibility.
5. Use the [verification runbook](../harness/runbooks/verification.md). Exercise unit, integration and contract suites on the same source, controlled rejection and recovery, restored generations, browser workflows and CI. Keep evidence and temporary builds outside the checkout. Record skipped and environment-only results explicitly.
