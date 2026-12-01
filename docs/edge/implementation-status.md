# Edge-Center Implementation Status

## Phase Summary

| Phase | Scope | Status | Verification Evidence |
|---|---|---|---|
| P0 | Legacy Edge retirement (`apps/edge`, `/api/v1/edge-sync/*`, `factorix_edge`) | Done | Commit `241892e`: `tsc --noEmit` 0 errors; pytest unit/contracts/acq/safety/simulators `1407 passed` |
| P1 | Installation singleton (`0016`), capabilities, TLS identity, dual `:8080`/`:8443`, role supervisor, Setup UI | Done | `0016_installation_profile (head)`; pytest unit/contracts/acq/safety/simulators `1413 passed, 2 warnings`; `tsc --noEmit` & Vite build 0 errors |
| P2 | Secure LAN pairing & Edge fleet registry | Pending | — |
| P3 | Metadata & Resource/Signal/Model catalog replication | Pending | — |
| P4 | Durable journal/outbox, live+historical delivery & dual ACK | Pending | — |
| P5 | Center source resolvers, historical/live read adapters & Fleet UI | Pending | — |
| P6 | Isolated 1C+2E multi-node E2E, fault injection, 10-Edge sim & live upgrade | Pending | — |
