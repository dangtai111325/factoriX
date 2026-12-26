# Installation profile, role capabilities, pairing and machine auth

The identity of this installation and the machines that belong to it: roles, capabilities, TLS identity, and the fleet operations that pair and track Edge appliances.

## What it owns

- Installation settings and capability reporting.
- Machine authentication and the fleet service that records edges and their state.
- TLS identity material used when an Edge talks to a Center.

## Entry points

- [apps/center/src/factorix/application/installation/service.py](../../../apps/center/src/factorix/application/installation/service.py)
- [apps/center/src/factorix/application/installation/capabilities.py](../../../apps/center/src/factorix/application/installation/capabilities.py)
- [apps/center/src/factorix/application/installation/tls_identity.py](../../../apps/center/src/factorix/application/installation/tls_identity.py)
- [apps/center/src/factorix/application/fleet/service.py](../../../apps/center/src/factorix/application/fleet/service.py)
- [apps/center/src/factorix/application/fleet/machine_auth.py](../../../apps/center/src/factorix/application/fleet/machine_auth.py)
- [apps/center/src/factorix/application/fleet/endpoint_policy.py](../../../apps/center/src/factorix/application/fleet/endpoint_policy.py)

## Where the data lives

- Installation and fleet state live in PostgreSQL; certificates live on disk.
- Edge liveness is derived from heartbeat reports. Heartbeat time is recorded at dispatch and the running appliance version is reported on each beat. If no version evidence is available, use Unknown rather than a guessed release.

## How to verify

- [apps/center/tests/unit/test_installation_and_roles.py](../../../apps/center/tests/unit/test_installation_and_roles.py)
- [apps/center/tests/unit/replication/test_pairing_and_fleet.py](../../../apps/center/tests/unit/replication/test_pairing_and_fleet.py)
- [apps/center/tests/unit/test_release_readiness_m2_m3.py](../../../apps/center/tests/unit/test_release_readiness_m2_m3.py)

## Related flows

- `edge-reconnect` — Edge reconnects to Center: leases, backoff, and dual acknowledgement
- `session-csrf` — Signing in and every write that follows: session cookie plus CSRF header

## Invariants that hold here

- `pairing-requires-trust` — An Edge joins the fleet through an explicit trust exchange

## Gotchas

- Pairing is an explicit exchange ending in credential confirmation; there is no auto-enrolment.
- A machine credential is not an operator session and must not be accepted by operator routes.
