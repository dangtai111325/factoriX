# Edge-Center Implementation Status

> [!IMPORTANT]
> The table below summarizes historical implementation milestones, not the current release gate. Current verification and open gaps are recorded in the [review remediation report](evidence/review-remediation-report.md) and [acceptance traceability](evidence/acceptance-traceability.md). In particular, the P6 exercise on migration 0019 used simulated peers alongside two deployed Edges and does not satisfy the full Windows installer, ten-installation, or GUI acceptance requirements.

## Phase Summary

| Phase | Scope | Status | Verification Evidence |
|---|---|---|---|
| P0 | Legacy Edge retirement (`apps/edge`, `/api/v1/edge-sync/*`, `factorix_edge`) | Done | Commit `241892e`: `tsc --noEmit` 0 errors; pytest unit/contracts/acq/safety/simulators `1407 passed` |
| P1 | Installation singleton (`0016`), capabilities, TLS identity, dual `:8080`/`:8443`, role supervisor, Setup UI | Done | `0016_installation_profile (head)`; pytest unit/contracts/acq/safety/simulators `1413 passed, 2 warnings`; `tsc --noEmit` & Vite build 0 errors |
| P2 | Secure LAN pairing & Edge fleet registry (`0017`, TLS pinning, SSRF policy, machine auth, heartbeat) | Done | `0017_fleet_trust_and_pairing` -> `0018_replica_catalog`; `test_pairing_and_fleet.py` + full suite `1422 passed` |
| P3 | Metadata & Resource/Signal/Model catalog replication + mounts (`0018`, allowlist/redaction, immutable IDs) | Done | `0018_replica_catalog (head)`; `test_catalog_and_mounts.py` + `tsc --noEmit` & Vite build 0 errors (`1422 passed`) |
| P4 | Durable journal/outbox, live+historical delivery & dual ACK (`0019`, policy precedence, quota/backfill, epoch fence) | Done | `0019_replication_engine (head)`; `test_sync_engine_and_ack.py` + full suite `1426 passed` |
| P5 | Center source resolvers, historical/live read adapters & Fleet UI | Done | `test_center_adapters.py` + full unit/contracts/acq/safety/simulators `1431 passed`; `tsc --noEmit` & Vite build 0 errors |
| P6 | Isolated 1C+2E multi-node E2E, fault injection, 10-Edge sim & live upgrade | Done | Multi-node E2E + WAN 50/50 parity + restart recovery + 10-Edge benchmark (`1750/1750`, `88.0 ev/s`, `401` revoke, `EPOCH_FENCED`), browser walkthrough (`:18080` Center + `:18081` Edge A, 0 console/HTTP>=400 errors), and live `:8080` upgrade (`0019_replication_engine`, `EDGE`, 16/336/9 preserved) in [benchmark-and-e2e-report.md](evidence/benchmark-and-e2e-report.md); full Python suite `1431 passed` |
