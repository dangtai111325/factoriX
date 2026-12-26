# Distributed Edge and Center acceptance

In Historian, compare identical closed windows by origin, mode, unit, row count and timestamps. Verify raw gaps strictly above the server threshold, including window edges. Check maximum silence independently of time coverage. An empty latest-only mirror or a truncated page must not imply a collection outage.

Read the [operator guide](../../wiki/van-hanh-edge-center.md), [replication contract](../knowledge/domains/replication-edge.md), [freshness rules](../knowledge/domains/live-freshness.md) and [verification rules](verification.md). Record build identity, applied schema, time zone, measured clock uncertainty, loaded policies, scope revision and active counts for each installation before a trial. Record application and storage identities separately. Never log credentials or raw process values.

Use the [replication network runbook](replication-network.md) to reproduce the isolated upgrade, traffic and outage trials.

## Exercise the HTTP commit boundary

On an isolated Edge, create an empty zone and a separate machine. Submit a move into the zone and an archive of that zone concurrently. Expect one success and one HTTP 409. Read both records immediately. Either the zone is active with its child, or the zone is archived and the machine remains outside it. Reverse the request order and repeat. Verify that a committed edit reaches Center through the catalog. An archive acknowledged by Edge must never allow a subsequent move into that archived parent.

Run `test_http_commit_boundary.py` in the unit suite and `test_move_and_archive_cannot_leave_an_active_child_under_an_archived_parent` in the guarded PostgreSQL integration suite. Integration tests reset the test database. Use an isolated test deployment with the repository safety guards enabled.

## Verify an interrupted Center link

On a disposable deployment, record the last successful heartbeat and the acknowledged operational sequence on each Edge. Stop only Center. Keep local acquisition running. After more than 20 seconds without a successful heartbeat, refresh Center Connection and Sync Health on Edge. Expect OFFLINE, a visible link warning and unchanged pairing. Check that live local data continues and pending work accumulates. Restart Center, confirm ONLINE after a new acknowledgement and wait for the contiguous applied sequence to pass the outage window. Check freshness separately. An online link does not guarantee an empty queue. Verify local pause separately from the effective pause and security state.

Run the heartbeat boundary tests in `test_sync_heartbeat.py` and the UI cases in `centerLink.test.ts`.

## Establish ownership and reconcile changes

1. Choose two distinct origins with identical resource codes. Capture their source IDs, parent chains, active bindings, visible signals, history policy and latest timestamps. Record the Center-owned parent and mount roots. Check that each branch identifies its origin without relying on color.
2. On an authorized demo Edge, change one label and move a child. Check the catalog revision applied at Center, open tree, selectors and binding identity without reloading. Repeat with a compound operation such as inserting a parent or promoting children. Confirm the other origin and the common Center parent did not change. Restoring a removed parent may require explicitly moving promoted children back.
3. With a reversible leaf, verify the tombstone removes it from current selection and freshness counts. Check historical retention separately from current read authority. Restore via Archived resources and verify source identity and the original relationships. Do not use a destructive reset to test archive.
4. Keep a published dashboard open. Narrow sharing for one input, wait for the new scope and catalog, then recheck direct lookup, live, model, history, Stored, export, picker, saved dashboard and a new session. Retained identifiers must not grant access. Check cache invalidation on reconnect. Verify incomplete summaries suppress totals and agree with persisted quality. Reopen access from the owning Edge and check identity, recovery, policy and any gaps. Absence during revocation is not an invitation to bypass scope through backfill.

## Measure delivery and recovery

- Preselect variable and constant sources by origin and protocol. Separate idle, concurrent browser traffic, disconnect, catch-up and steady windows. Capture CPU throttling, disk latency, memory, queue depth, retries, oldest pending timestamp, quarantine deltas and freshness counts. Observe both origin-specific tails and the combined distribution.
- Use the [opt-in trace](../../apps/center/src/factorix/application/live_trace.py) only in a bounded measurement. Correlate by event digest. T0 is source time, T1 last acquisition, T2 advanced Edge state, T3 send, T4 receive, T5 Center apply. Count missing clocks, superseded and unmatched observations. T2 to T5 is transport plus queueing and application. A rendered sample requires the same signal and sample time in the browser. Report polling uncertainty, visible coverage and missing observations. Do not label an API or commit timestamp T7.
- Pause one peer locally for a fixed interval with a scheduled end and an observer. Verify continued acquisition at both sites, independent traffic at the other peer, stale values with age, and a partial model without synthetic totals. Resume and time first fresh, all fresh, complete model, history applied and backlog drained separately. Reverse peers. A local pause measures controlled suspension. Test loss of the Center process separately where authorized.
- For a half-open UTC interval compare required events on both physical stores and the receiver ledger by origin, source, epoch, event identity, event time, quality, value and unit. Confirm no extras or duplicate effects. Compare local managed recordings against their configured sampling rules. A receipt count alone does not establish materialization.
- Restore the operating configuration, disable tracing after collection, verify identity and policy, remove test-only data by attributable identifiers and inventory residual artifacts. Keep release checks, evidence and unresolved exclusions with the exact revision tested.

## Check operator selections

- Use the 1,029-row catalog regression in `apps/web/tests/signalCatalog.test.ts` to check numeric ordering, search and CSV selection across 999, 1,000, 1,001 and the final row. Compare matching counts with the visible export button. Inspect the origin columns on two identical machine codes. Verify negative measurements and unconfigured units.
- Compare Last signal read on Connections against the newest visible acquisition from the same installation. Last reported success is connection metadata. Confirm selection does not borrow timestamps from a different origin.
- After an application restart, verify both origin catalog application times and filter by a known connection on each Edge and Center. Matching catalog revisions alone do not prove that signal-to-connection links were rebuilt.

- In two-origin Live comparisons, test numeric FULL_HISTORY at 15 minutes, 1 hour and 6 hours. If the raw result exceeds the point limit, auto resolution must query the whole window with no interpolation. Check that the last bucket reaches the most recent available interval. Keep operational and recorded streams distinct. Raw export must retain event identity and quality.
- Leave fleet status open for two refresh periods. Switch filters rapidly and return from a hidden tab. Check status and notices without resetting a sharing, policy or backfill draft.
- Search for two identical asset codes, including a code containing the digits of one origin label. Check Ctrl+K and Signals with and without that label. In Knowledge Graph check Enter, Shift+Enter, next, previous, branch colors and fit. Focus should bring the selected node into reading range even if the full graph is scaled down.
- In Historian select same-named signals from two Edge origins. Check the live strip, series chips and hide/remove actions by name. Compare the Records badge with all unfiltered rows or buckets. After narrowing by quality, compare the filtered table with the unfiltered badge separately. The export estimate counts the underlying readings.

## Reference run on the two-plant demo

Application 634c2fc, 2026-12-21 20:33:24 to 22:33:24 UTC. Keep the sample scope with these figures. Repeat the checks on the target network and hardware before setting deployment expectations.

- Both 30-minute windows covered 450 applied IDs per origin. Across both windows 3,230,154 of 3,236,150 Edge commits matched Center applies. The remaining 5,996 lacked a matching send. Count them separately from history. The combined-origin T2 to T5 p95 was 595 ms and 483 ms respectively. A single cluster included 233 pairs over two seconds.
- Visible Signals observations with a source clock covered 18 IDs from one origin and 22 from the other. Across the two runs, source to first DOM observation p95 was 2,157 and 2,166 ms on the Edges and 2,371 ms at Center. The two-second Edge goal remains open. Investigate acquisition phase and browser delivery independently. Do not claim first paint, all-ID timing, or WAN performance from these figures.
- All 121 minute checks found 450 current signals per origin under five seconds old. There were no new database deadlocks or restarts. One OPC UA timeout and late response occurred. Monitor per-process memory beyond two hours before extrapolating.
- Four operational history streams matched at Edge TDengine, Center ledger and Center TDengine for all 28,790 events, including the gap relative to a nominal 28,800 readings. Verify by identity even for unchanged values. The 1,440 Center Stored rows matched independently. Capture model snapshots promptly because their comparison window can be shorter.

## Verify application replacement in place

| Responsibility | Edge | Center | Shared |
|---|---|---|---|
| OT and history | Acquire, spool, ingest, authorize export and keep local history | Materialize permitted replica history and run local enterprise models | UI, identity, storage services and the application image |
| Asset ownership | Mutate the local catalog and its ordered journal in one transaction | Keep a local parent and read-only per-origin projections | An installation keeps its own ID, tenant and storage |
| Live | Send the newest authorized representation | Apply by origin and mapped ID | HTTP and HTTPS have separate hubs. Only the leader schedules writers |

The source directory `apps/center` also contains Edge services. Verify the installation role and effective capabilities before selecting checks.

1. Record commit, image ID, release metadata, schema head, installation and site aliases, ports, mounts, roles, peer and scope fingerprints. Prepare the original immutable image. Compare configuration without printing environment files. Build from a clean committed tree. Reject drift before stopping any app.
2. For an approved interruption use the lower safe time across both outboxes and the shared disk. Subtract the measured recovery reserve, leave headroom and recheck after build. Check broker, inflight work, acquisition spool, gap count and active shares. Resume the original Center early if the margin falls. Do not treat raw capacity as a downtime budget.
3. Stop only the target application gracefully. Verify exit, drain and loss counters before starting its replacement. Never run two collectors for one factory. Preserve data services, pairing, Agent state and control mounts. Roll back an incompatible app using the previous compatible image. Do not roll back just one database.
4. Separately time readiness, latest acquisition, peer online, receipt, application and backlog drain. Compare stable UTC windows before, during and after the change. Distinguish source downtime, skipped observations, retained but unauthorized history and pending work. Recheck irreversible operations only with isolated fixtures.

## Exercise the failure boundaries

| UI action | Contract or effect | Verification |
|---|---|---|
| Backfill preview and create | POST /api/v1/sync/backfill/preview and POST /api/v1/sync/backfill | Reorder and remove a peer during preview. Pin origin and scope. One intent retries with one key. A changed request using the same key conflicts. |
| Progress, Backfill and cancel | Inspect queue by origin and job state separately | Use 499, 500 and 501 rows, equal timestamps, quota at a UTF-8 boundary, interruption, changed policy, cancellation and a late progress report. Verify applied rows separately from COMPLETE. |
| Signal edit or published dashboard mutation | Domain transaction plus catalog journal | Force journal failure in a fixture. Expect rollback and no success response. Recheck both peers after restore. |
| Dashboard viewer and single-panel edit | Published revision, draft version, origin-specific history | Freeze an in-flight multi-origin request. Advance one epoch, resolve the old request last. Check the other series, selection, layout and unchanged widgets. |
| Software Updates | GET /api/software-updates/status and signed Agent status | Compare managed and running revisions. A mismatch of full Git identifiers must block Apply. Do not trigger an update to verify status. |

For coverage, expand each route into control, role, prerequisites, action, API, expected mutation, reload, cleanup and evidence. Count verified actions individually. A route visit proves only navigation.

## Measure without confusing transport and display

T0 source, T1 acquisition, T2 Edge commit, T3 send, T4 receive, T5 Center commit, T6 browser frame and T7 DOM render require the same origin, signal, epoch and event. Report missing source clocks, callback delay and observer overhead. A server ACK is never a DOM timestamp. Test both listeners. Compare the same factory across builds with matched window, protocol, load and policy. Classify as improved only beyond repeated control noise with confidence bounds and no correctness regression. Name inconclusive measurements separately from equivalence and regressions.

### Opt-in browser timing capture

Enable `FACTORIX_LIVE_TRACE=1` only for the approved measurement window on each measured instance. It also enables the existing T2–T5 log trace. Record the image, instance, time synchronization and trace overhead for each run. Disable it after the trial. The default is off.

In System Settings → Browser timing capture, select up to 32 representative signals and start capture. Open Signals in the same tab. The server issues a 300-second lease, renewed by the open tab every 120 seconds, with a hard limit of 7,800 seconds. Browser throttling, sleep, logout or a process restart can terminate capture. Start a separate session if it expires. Use at least ten changing signals per origin and include a constant and a Boolean when available. Only Signals catalog value cells are instrumented.

T6 is the browser WebSocket frame callback timestamp before JSON parsing. T7 is the React layout effect after the value cell's DOM commit. It does not measure pixel paint. Visibility records whether the tab and, for T7, the cell are in the viewport. Hidden, offscreen and unmatched observations must be reported separately. Correlate the event digest with T2/T5; never match on rounded timestamps or names. Legacy rows without sufficient source evidence do not produce a digest. An unchanged value, coalesced frame or offscreen row may have no T7.

The administrator who started the session can read `GET /api/v1/system/browser-trace/{id}?after=0&limit=1000`, then continue with `next_after` while `has_more` is true. Poll regularly during long trials and retain the returned metadata in the approved evidence location. The ring holds 50,000 rows; record `lost_before` and `client_dropped`. The UI export is suitable for short captures. A stop or expiry leaves a brief readout window. No business values, payloads or credentials are captured. The buffer is process-local and disappears on restart. Do not interpret missing rows as proof of a dropped business event.

The start, renew, stop and rows endpoints require `admin.system`. The client buffers bounded metadata and retries idempotent batches. Compare runs with tracing enabled consistently, report clock uncertainty and the observer's extra requests, and exclude hidden-tab samples from visible UI latency claims.

## Verify late responses and revocation

- In a separate QA session, subscribe on /stream, sign out through POST /api/v1/auth/logout and verify GET /api/v1/auth/me returns 401 for that session. Check that the next authorization check closes the stream with 4401, without a client ping. Distinguish bytes already sent before logout from a newly authorized send. Verify unrelated sessions stay active. Run test_websocket_rechecks_session_before_first_outbound_batch.
- POST /api/v1/sync/backfill/{job_id}/cancel returns the persisted state. Race cancellation against completion on an isolated runner. Verify the winner by reading GET /api/v1/sync/backfill. Progress cannot reopen a terminal job. A successful response alone does not prove cancellation.
- For coverage, compare the Center preview against granted mappings, applied history, stream kind, selected field and current origin epoch. Compare physical storage separately. A missing bound or estimate means unknown. Confirm no information about an excluded source appears in selected coverage.
- Re-run the mixed scalar and UTF-8 credit boundary cases in test_live_sender.py. Record wire equality, including validation errors and zero credit. Compare first and burst delivery in test_listener_reliability.py. Per-frame session checks, browser buffering and observer traffic must be included when reporting live performance.

### Quick search on Edge and Center

Use the top bar to find a known storage object. Replace the query with a unique
non-match. While waiting for the catalog, neither clicking nor pressing Enter
may select the old storage page. Check local sections remain usable. Try a
one-character query, Escape, then reopen. Verify against the current bundle.

### Interrupted JSON writes

Use apps/web/tests/writeConfirmation.test.ts to exercise a lost response before
and after HTTP headers. Verify that an incomplete body cannot acknowledge a
dashboard write. A successful guarded update returns the same dashboard, its
document and exactly the next version. Version conflicts must remain distinct
from an unconfirmed save. Check the draft or revision history before retrying.
Keep HTTP 204 for deletion and valid JSON null where allowed by the endpoint.

### Edge Live consistent reads

Read peer, policy, resource mappings and generation together in a read-only
repeatable-read transaction for the background sender. The activation path
retains its existing transaction and advisory lock. Test epoch changes after
context lookup but before a snapshot or a key refresh. A mismatch requires a
new session and snapshot. A complete periodic enumeration replaces the
same-cycle key refresh, without suppressing the independent notification feed.
See apps/center/tests/unit/replication/test_live_sender.py.

### Dashboard access

With only dashboard.read, check the list, draft card, templates and direct
Studio URL. Keep Open and both JSON exports. Hide editing, import, duplicate,
deletion and template writes. A direct Studio URL redirects to the viewer
before loading the draft. Repeat with dashboard.write on a local dashboard.
Panel editing stays unavailable in kiosk and remote views. Test UI affordances
separately from API authorization. See apps/web/tests/dashboardAccess.test.ts
and apps/center/tests/unit/test_authorization_and_audit.py.

### Poll timing

When several signals on one polling job have a shared gap, correlate the Edge
application log entry `Poll overrun` with the gap and the job's failure log.
A completed cycle past its next due time reports scheduling lag, the whole
read call (including connection and mapping) and emit time in milliseconds.
Each job reports at most once per minute. These timings include event-loop
waits. They cannot identify a remote device or a network as the sole cause.
A failed read follows the existing error and retry path. Never fill missing
history by repeating a last-known value.

### Signals export and origin

Filter a shared signal key on two Edges and on Center. Compare the Center CSV
`origin_signal_id` against each local CSV `signal_id` within the correct
`origin_installation_id`. The Center `signal_id` remains the mapped ID.
Test a mixed local/remote page boundary and an origin-only request. Verify
revoked and unmapped rows are still excluded. See test_center_catalog_read_paths.py
and test_real_pg_picker_same_name_origins_and_missing_identity.

### Health and diagnostic evidence

On each installation, open Administration → Health and storage. Confirm the installation identity, build and role. Compare current resource pressure, connection evidence, peer heartbeat and the independently applied Live and History checkpoints. Check the oldest pending output and traffic observations before and after restoring a stalled destination. Keep unknown intervals separate from observed zero counts. Verify pressure thresholds using isolated counters or a disposable volume. Leave existing process data and delivery backlogs in place.

On an isolated fixture, place a synthetic marker in an error message and connection label. Download the reviewed diagnostic JSON as Administrator. Verify the marker, raw values and secret fields are absent. Check the audit event and request ID, then repeat as a restricted user and verify denial. Keep only sanitized evidence.
