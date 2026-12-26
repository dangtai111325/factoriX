# Known discrepancies

Claims and line numbers below refer to the original `5bb8200` snapshot. The table records disposition in the Harness delivery. Each entry states the original claim and the source that contradicts it. "Verified" means the file was read in this pass (read-only, over SSH); no product test was executed and nothing was run against a production system. Entries marked GAP are missing coverage rather than contradictory prose.

Owner column: `docs` = the markdown owner (README.md / docs/README.md / apps/README.md / tests/README.md), `code` = application change, `ci` = pipeline wiring. Only documentation can be corrected in the Harness delivery; product and test gaps are explicitly retained.

| ID | Severity | State | Subject |
|---|---|---|---|
| D1 | high | DOC_FIXED | `STANDALONE` installation role has no implementation |
| D2 | high | DOC_FIXED | `FACTORIX_COLLECTOR_MODE=edge` and the `factorix_edge` daemon are documented as selectable but retired |
| D3 | medium | DOC_FIXED | Appliance is not limited to port 8080 |
| D4 | medium | DOC_FIXED | Modbus RTU is documented but not implemented |
| D5 | medium | DOC_FIXED | Version matrix pins RabbitMQ 4.0 / TDengine 3.3.6.13; compose pins 4.4 / `tdengine/tsdb:3.4.3.9` |
| D6 | low | OPEN | Health service docstring cites the deleted `modules.edge_sync` |
| D7 | medium | GAP | The only frontend test is not executed by any script or CI job |
| D8 | medium | GAP | Global search endpoint has no test and is outside the golden route lock |
| D9 | low | RESOLVED | Only the two Data Analyst routes expose a preview |
| D10 | low | OPEN | `ROUTE_TITLES` has an `/admin` key that matches no route |
| D11 | low | GAP | Legacy PostgreSQL retention routes are mounted without any test |
| D12 | low | DOC_FIXED | Test README names a compose service `sim`; the service is `simulators` |

---

## D1 — `STANDALONE` role

- Claim: the image is started "theo *vai* của installation (`EDGE`, `CENTER`, `STANDALONE`)" — `apps/README.md:4`; `STANDALONE` also appears in the deployment text of `docs/README.md` (lines 187, 2815, 2837, 3841).
- Verified: `apps/center/src/factorix/application/installation/capabilities.py:7` defines `ROLES = frozenset({"EDGE", "CENTER"})`, and `capabilities_for_role` raises `422 INVALID_ROLE` ("Deployment role must be EDGE or CENTER") for anything else (lines 44-54). `infrastructure/docker/entrypoint.sh:122-155` only branches on `EDGE` and `CENTER`; any other persisted value leaves the supervise loop spinning with no workers.
- Impact: an operator who provisions `STANDALONE` gets an appliance whose workers never start, and no validation error at boot.
- Owner: docs (drop the role) or code (add the role and its branch) — pick one deliberately.

## D2 — retired `edge` collector mode

- Claim: the entrypoint supervises `factorix_acquisition` + `factorix.ingestion` "ở chế độ `acquisition`, hoặc `factorix_edge` ở chế độ `edge`", and `FACTORIX_COLLECTOR_MODE` is `acquisition` or `edge` ("rollback có chủ đích") — `README.md:103` and `README.md:108`. `docs/README.md` still describes the daemon at lines 3793-3813, 4007-4034.
- Verified: `infrastructure/docker/entrypoint.sh:98-102` prints "FACTORIX_COLLECTOR_MODE=edge is deprecated and ignored; legacy factorix_edge daemon is retired" and starts nothing for it. Worker start-up is decided by `installation_profile.role` (lines 104-155). No `factorix_edge` package exists in the tracked tree (`apps/` = `acquisition`, `center`, `shared`, `web`); the only remaining references are that warning, `probes.py:121` and a safety test assertion.
- Impact: the documented rollback path does not exist; `docker-compose.yml:100` still forwards the variable, so the mistake is easy to repeat.
- Owner: docs (mark as removed) plus a note in the compose comment.

## D3 — appliance ports

- Claim: "Chỉ cổng `8080` của appliance mở ra ngoài" — `README.md:68`.
- Verified: `docker-compose.yml:92-94` publishes `8080:8080` **and** `8443:8443`, and `entrypoint.sh:164-167` starts a second uvicorn on 8443 with the installation TLS certificate (`tls_identity`). Only the three data services are bound to `127.0.0.1`.
- Impact: firewall and exposure reviews based on the README miss the HTTPS listener.
- Owner: docs.

## D4 — Modbus RTU

- Claim: acquisition connectors are "5 giao thức: Modbus TCP/RTU, OPC UA, MQTT, HTTP(S) pull, WebSocket" — `apps/README.md:58`.
- Verified: `connectors/modbus.py` documents "Modbus TCP read-only client" and the acquisition tests are TCP-only (`tests/simulators/ot_simulators.py` serves Modbus TCP on 15020). A case-insensitive search for `rtu` across `apps/acquisition` and `apps/web` returns no serial/RTU reference; the only hits are substrings like "startup". The web protocol label is `Modbus TCP` (`apps/web/src/lib/protocols.ts:7`).
- Impact: an operator with RTU-only hardware plans a deployment that cannot work.
- Owner: docs.

## D5 — pinned versions

- Claim (Part V, "Verified Version & License Matrix", `docs/README.md` §1): RabbitMQ `rabbitmq:4.0-management-alpine` (4.0.9, Erlang 27.3.4.19) and TDengine `tdengine/tdengine:3.3.6.13`; §2 repeats "Empirical POC Findings (TDengine 3.3.6.13 & RabbitMQ 4.0.9)".
- Verified: `docker-compose.yml:49` and `.github/workflows/ci.yml:70` use `rabbitmq:4.4-management-alpine`; `docker-compose.yml:71`, `docker-compose.test.yml:50` and `.github/workflows/ci.yml:82` use `tdengine/tsdb:3.4.3.9`. Only PostgreSQL (`postgres:17-alpine`) agrees.
- Impact: the "verified" matrix describes a stack that is no longer the one shipped or tested; two docstrings repeat the drift (`apps/center/tests/integration/rabbitmq/test_broker.py` "RabbitMQ 4.0", `tests/integration/tdengine/test_tdengine_poc_and_compiler.py` "TDengine 3.3.6.13").
- Owner: docs; the code pins are the source of truth.

## D6 — deleted module referenced by a docstring

- Claim: `health_service.py:8` lists evidence kind "`apply_edge_reports` legacy Edge heartbeat reports (`modules.edge_sync`, Edge mode)".
- Verified: `apps/center/src/factorix/modules/` contains 31 modules and no `edge_sync.py`; nothing imports `factorix.modules.edge_sync`. `apply_edge_reports` (line 317) is exported (line 53) but called nowhere in the tracked tree — the live evidence paths are `apply_collector_reports` (`factorix_acquisition/pg_control.py:174`), `note_samples_pg` (`application/ingestion/latest_state.py:268`) and `note_samples` (`adapters/legacy_pg_telemetry/ingest.py:616`).
- Impact: a reader of the single-writer invariant is sent to a module that no longer exists.
- Owner: code (docstring + unused export) — the deletion must keep `tests/unit/test_health_single_writer.py` green.

## D7 — GAP: unexecuted frontend test

- Claim: the web app is type-checked and built in CI (`.github/workflows/ci.yml:46-51`: `npm ci`, `npm run check`, `npm run build`), which is the only quality gate named in `apps/README.md:98-99`.
- Verified: `apps/web/package.json:6-11` declares no `test` script, and `apps/web/tests/dashboardExtra.test.ts` (206 lines, `node:test`) is referenced by no script, workflow step or import. Its subjects (dashboard transforms, document upgrade, property bindings, time sync) therefore have no executed coverage.
- Impact: the TypeScript mirror of contracts that the server validates (`dashboard-document-schema`) can drift unnoticed.
- Owner: ci (add a `node --test` step).

## D8 — GAP: global search

- Verified: `transport/http/routers/search.py:20` registers `GET /api/v1/search` (resources, connections, signals, 8 rows each) and `apps/web/src/components/shell/SearchModal.tsx` renders it. A search of `apps/center/tests` finds no reference to this route; `tests/unit/test_golden_contracts.py` locks `/api/v1/overview`, `/api/v1/storage/overview`, `/api/v1/audit-events` but not `/api/v1/search`, and `tests/contracts/test_route_table.py` does not include it either.
- Impact: the endpoint can change shape or disappear without a failing test.
- Owner: code/tests (add it to the golden route lock).

## D9 — Data Analyst previews

Only Analysis Workspace and Advanced Trends in Data Analyst are marked Coming soon. They keep their original analytics URLs. Dashboard and Historian are live features, as are the access-controlled pages for reports, alarms and administration. Keep preview links in `apps/web/src/pages/FutureModules/analysisNavigation.ts` synchronized with the sidebar, breadcrumbs and router.

## D10 — orphan route-title key

- Verified: `ROUTE_TITLES` in `apps/web/src/App.tsx:95` maps `'/admin'` to "Administration", but the registered coming-soon routes are `/administration/*` and `/administration` (lines 181-182) and the sidebar links to `/administration` (`Sidebar.tsx:129`). `PageTitleUpdater` matches by `startsWith`, so `/admin` never matches.
- Impact: none at runtime; misleading for the next navigation change.
- Owner: code (one-line deletion).

## D11 — GAP: legacy retention surface

- Verified: `transport/http/routers/retention.py` is registered at `transport/app.py:231` on top of `adapters/legacy_pg_telemetry/retention.py`, which maintains policies over the Edge-era `observations` table family. No test file references either module (the only references are the admin router and `_app_compat` re-exports).
- Impact: a mounted, mutating API (create/enable/execute retention) with no coverage and a legacy data-ownership story.
- Owner: product decision (retire or cover).

## D12 — compose service name

- Claim: "service `sim` của `docker-compose.test.yml` chạy cùng suite này" — `tests/README.md:32`.
- Verified: `docker-compose.test.yml:62-64` declares the service as `simulators` with `profiles: ["sim"]`. There is no service named `sim`.
- Impact: `docker compose --profile sim up` works, `docker compose up sim` does not — the doc mixes the two.
- Owner: docs.

---

## Checked and consistent (not discrepancies)

These were suspected while reading and are recorded here so they are not re-investigated:

- Historical migration head at the review snapshot was `0030_outbox_dispatch` (down revision `0029_signal_raw_policy`). README, apps/README, infrastructure/README and clean-state allowlist were synchronized. Historical `0024` references in old review records are historical only.
- `apps/README.md:25` says `modules/` holds "31 mô-đun"; the directory holds 31 modules plus `__init__.py`.
- `apps/README.md:58` "5 protocol" count matches `apps/web/src/lib/protocols.ts` (mqtt, modbus, opcua, http, websocket).
- Route table: `/api/v1/edge-sync/*` is documented as permanently retired and is pinned as such by two tests (`test_route_table.py:68`, `test_removed_features.py:26`).
- `README.md:148-153` claims per-signal epoch fencing, dedup by `event_uid` and ACK-after-TDengine-commit; the stage modules named there exist (`application/ingestion/{decode,persist,td_write,latest_state,notify}.py`) and the end-to-end assertion exists in `tests/integration/ingestion/test_ingestion_e2e.py` (integration-only, not executed here).
- `tests/README.md:53-71` guard semantics match `tests/integration_guard.py`'s stated two layers; the guard tests are part of the unit CI job (`.github/workflows/ci.yml:37`).

## Guide coverage boundary

The user manual covers workflows and the primary Console controls; a read-only Edge walkthrough does not verify backend writes, conditional Center views, every nested dialog/keyboard state or individual device behavior. Classify those as source-documented or unverified, not GUI acceptance. See the [control reference](../../wiki/thao-tac-web-console.md) and the [verification runbook](../runbooks/verification.md).

## Current scope for 1.1.2

1.1.1 remains a pre-release. An earlier Agent rejected retained storage after a prior application upgrade. The 1.1.2 host tooling checks recorded versions and provides a separate Agent refresh. The original line references below and above this section are historical. The root README now directs readers to the wiki and contracts. The online media use a pinned root. Validation must distinguish the signed channel from a GitHub release and confirm the update from each console. A manual replacement of the running image can leave a stale installation record. See [OTA acceptance](../runbooks/ota-release.md#operator-acceptance).

## 1.1.0 verification boundaries

- The [source catalog tests](domains/operator-sources.md) cover identity and pagination with two origins of 450 points each. For throughput, latency and resource limits, record the topology, interval, hardware and elapsed window in the [acceptance runbook](../runbooks/edge-center-acceptance.md).
- [Formula inspection](domains/operator-sources.md) can expose only the input evidence retained for the committed evaluation. Legacy records can lack that evidence.
- [Output metrics](domains/integration-outputs.md) measure delivery up to the acknowledged transport boundary. End-consumer processing needs recipient-side observations.
