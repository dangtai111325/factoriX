# Connection health, collector status, probes and overview

Whether the platform is actually working: readiness and liveness probes, pipeline health, broker depth, collector status and the overview aggregation an operator sees first.

## Storage measurements

The Overview separates the tenant raw-history snapshot and the PostgreSQL database footprint. TDengine disk counters are scoped by database, include WAL, and remain physical engine estimates after a logical delete; PostgreSQL uses its whole-database size. Missing component measurements are not zero. Snapshot age and the page refresh time are distinct; use the cached snapshot boundary instead of querying all raw history per page refresh. The retained raw points/day metric is not disk growth. Recording outbox and Edge replication queues are distinct, as are ingestion and replication quarantine. Overview explicitly marks history snapshots older than five minutes as stale. The combined bytes are added before display rounding; resource type detail covers all reported categories.

## Administration → Health and storage

The Administrator view at \`/administration/health\` reads \`GET /api/v1/system/health?minutes=60\`. It uses the installation's authenticated tenant. A request returns a point-in-time snapshot plus traffic for the requested UTC minute window. The latest minute may still be open. Refresh after a sample has arrived and the counter flush has completed.

- CPU uses cgroup CPU time divided by elapsed time and permitted cores. Memory shows cgroup bytes and the configured limit. An explicit unlimited cgroup is distinct from an unreadable limit. Both leave pressure unknown. Disk is the filesystem containing the appliance data directory. Warning starts at 80% and critical at 95%. At critical disk pressure the report worker stops before querying history or publishing files. It leaves telemetry, collector work and pending deliveries intact.
- PostgreSQL groups include table and index allocations. Historian disk counters are scoped to the tenant database. The managed group covers the PostgreSQL registry and recording outbox. When a source cannot provide a measurement, the page shows Unknown. The collector rate comes from a current ingestion heartbeat. Signal freshness covers up to 2,000 active local signals. Center also reports Edge signal freshness separately. It samples up to 2,000 active, accessible candidates from confirmed peers and counts only rows returned by the authorized replica reader. The page marks limited samples. The diagnostic export retains only counts by known state, the measured total and the limit flag.
- Use independent heartbeat and replication checkpoint timestamps to diagnose a peer. A recent heartbeat by itself establishes neither Live freshness nor historical completeness. Check the Edge's pending bytes against its sync quota. A paused link retains its distinct state. The Center reads its own applied checkpoint evidence, without initiating a reverse probe.
- The delivery queue shows active backlog, failed records and the oldest pending time. Monitor the destination separately from the source. MQTT QoS 1 acknowledgement indicates broker acceptance. QoS 0 records local best-effort completion independently. The integration traffic panel displays REST, WSS and outbound measurements. It reports histogram P95 upper bounds and distinguishes events, deliveries, attempts, retries and best-effort sends. A WSS frame measures local send time. End-to-end SLOs require an independent client or receiver.
- Metrics are batched in process and flushed every 15 seconds. Aggregation is by UTC minute, channel and fixed category. Unauthenticated counters are installation-wide. Minutes without observations have unknown coverage. Metrics and terminal delivery diagnostics have a seven-day retention window. The metrics endpoint accepts 1–1,440 minutes.

### Diagnostic download

Use Review diagnostic export to inspect the scope and choose a time window. The JSON download from \`POST /api/v1/system/diagnostics\` contains an allowlist of identity, resource, service and aggregate traffic measurements. It includes validated installation role, release metadata, protocol range and finite measurements. It has no device values, addresses, credentials, error text or raw logs. Check the returned request ID against the corresponding \`SYSTEM_DIAGNOSTICS_DOWNLOADED\` audit event. A failed audit prevents export. Keep the file in an authorized support location.

## What it owns

- Probe endpoints and their role-aware behaviour.
- The health service that merges collector and edge reports and sweeps stale ones.
- Pipeline and broker-depth health computations.

## Entry points

- [apps/center/src/factorix/application/health/system.py](../../../apps/center/src/factorix/application/health/system.py)
- [apps/center/src/factorix/application/integration_metrics.py](../../../apps/center/src/factorix/application/integration_metrics.py)
- [apps/center/src/factorix/transport/http/routers/system_health.py](../../../apps/center/src/factorix/transport/http/routers/system_health.py)
- [apps/center/src/factorix/application/health/health_service.py](../../../apps/center/src/factorix/application/health/health_service.py)
- [apps/center/src/factorix/application/health/broker_depth.py](../../../apps/center/src/factorix/application/health/broker_depth.py)
- [apps/center/src/factorix/domain/health.py](../../../apps/center/src/factorix/domain/health.py)
- [apps/center/src/factorix/transport/http/routers/probes.py](../../../apps/center/src/factorix/transport/http/routers/probes.py)
- [apps/center/src/factorix/transport/http/routers/overview.py](../../../apps/center/src/factorix/transport/http/routers/overview.py)

## Where the data lives

- Health rows and report windows live in PostgreSQL.
- Liveness is process-local; readiness also reflects dependencies and, outside the Center role, local OT.

## How to verify

- [apps/center/tests/unit/test_system_health.py](../../../apps/center/tests/unit/test_system_health.py)
- [apps/center/tests/integration/test_system_health.py](../../../apps/center/tests/integration/test_system_health.py)
- [apps/center/tests/unit/test_integration_metrics.py](../../../apps/center/tests/unit/test_integration_metrics.py)
- [apps/center/tests/integration/test_integration_metrics.py](../../../apps/center/tests/integration/test_integration_metrics.py)
- [apps/center/tests/unit/test_pipeline_health.py](../../../apps/center/tests/unit/test_pipeline_health.py)
- [apps/center/tests/unit/test_health_single_writer.py](../../../apps/center/tests/unit/test_health_single_writer.py)
- [apps/center/tests/unit/test_broker_depth.py](../../../apps/center/tests/unit/test_broker_depth.py)
- [apps/center/tests/unit/test_connection_health_windowed.py](../../../apps/center/tests/unit/test_connection_health_windowed.py)

## Related flows

- `signal-stale` — A value stops updating: STALE versus DELAYED versus BAD
- `center-ot-egress` — Center-owned OT configuration reaching a device: allowlist, secret, failure attribution

## Invariants that hold here

- `single-writer-health` — One writer owns connection health

## Gotchas

- Readiness deliberately skips local OT checks when the process role is Center.
- One component writes connection health; reports from acquisition and edges are merged as evidence.
- Do not turn a degraded dependency into an unready process without checking which probe you are editing.
