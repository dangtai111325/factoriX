# OT connections and commissioning tests

Bringing a connection from configuration to first good sample: probing the endpoint, testing a read, and only then trusting the signals defined against it.

## What it owns

- The commissioning service and its probe path on the Center side.
- The Edge-side commissioning handler that performs the actual read.
- The status surface that reports the last commissioning result.

## Entry points

- [apps/center/src/factorix/application/collector/connections.py](../../../apps/center/src/factorix/application/collector/connections.py)
- [apps/center/src/factorix/application/collector/commissioning.py](../../../apps/center/src/factorix/application/collector/commissioning.py)
- [apps/acquisition/src/factorix_acquisition/commissioning.py](../../../apps/acquisition/src/factorix_acquisition/commissioning.py)
- [apps/center/src/factorix/modules/protocols.py](../../../apps/center/src/factorix/modules/protocols.py)
- [apps/center/src/factorix/transport/http/routers/connections.py](../../../apps/center/src/factorix/transport/http/routers/connections.py)

## Where the data lives

- Commissioning results are transient status, not history.
- A successful probe proves reachability and decoding, not that the values are correct for the process.

## How to verify

- [apps/center/tests/unit/test_protocol_configs.py](../../../apps/center/tests/unit/test_protocol_configs.py)
- [apps/center/tests/unit/test_connection_health_windowed.py](../../../apps/center/tests/unit/test_connection_health_windowed.py)
- [apps/center/tests/unit/test_collector_address_commissioning_and_resource_moves.py](../../../apps/center/tests/unit/test_collector_address_commissioning_and_resource_moves.py)
- [apps/acquisition/tests/unit/test_acq_commissioning_http.py](../../../apps/acquisition/tests/unit/test_acq_commissioning_http.py)
- [apps/acquisition/tests/unit/test_acq_commissioning_ws.py](../../../apps/acquisition/tests/unit/test_acq_commissioning_ws.py)

## Related flows

- `start-collecting` — Start collecting: an operator config change becomes running acquisition jobs
- `center-ot-egress` — Center-owned OT configuration reaching a device: allowlist, secret, failure attribution

## Gotchas

- The Center never talks to a device itself; it asks the Edge, because only the Edge is allowed through the allowlist.
- A probe that succeeds and a poll that fails usually differ in address, unit or block size, not in network reachability.
- Commissioning does not create history. Nothing is recorded until a job runs.

The [OPC UA operator guide](../../../wiki/opc-ua.md) describes the pinned application identity profile and its limits. Exercise both commissioning and runtime with isolated, generated credentials. Do not silently fall back to an unprotected endpoint.
