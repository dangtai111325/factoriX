# OPC UA, MQTT, HTTP pull and WebSocket connectors

The non-Modbus connectors: OPC UA, MQTT subscription, HTTP pull and WebSocket. Same contract as Modbus, different transport mechanics and different failure shapes.

## What it owns

- Each connector's connect, read or subscribe path and its error mapping.
- Protocol-specific configuration parsing and payload mapping into observations.

## Entry points

- [apps/acquisition/src/factorix_acquisition/connectors/opcua.py](../../../apps/acquisition/src/factorix_acquisition/connectors/opcua.py)
- [apps/acquisition/src/factorix_acquisition/connectors/mqtt.py](../../../apps/acquisition/src/factorix_acquisition/connectors/mqtt.py)
- [apps/acquisition/src/factorix_acquisition/connectors/http_pull.py](../../../apps/acquisition/src/factorix_acquisition/connectors/http_pull.py)
- [apps/acquisition/src/factorix_acquisition/connectors/ws.py](../../../apps/acquisition/src/factorix_acquisition/connectors/ws.py)
- [apps/acquisition/src/factorix_acquisition/connectors/errors.py](../../../apps/acquisition/src/factorix_acquisition/connectors/errors.py)

## Where the data lives

- Subscription state is in memory; durability starts only when an observation reaches the publisher.
- Protocol credentials come from the Center snapshot, never from a local file.

## How to verify

- [apps/acquisition/tests/unit/test_acq_mqtt.py](../../../apps/acquisition/tests/unit/test_acq_mqtt.py)
- [apps/acquisition/tests/unit/test_acq_connector_stability.py](../../../apps/acquisition/tests/unit/test_acq_connector_stability.py)
- [apps/acquisition/tests/unit/test_acq_time_network_http.py](../../../apps/acquisition/tests/unit/test_acq_time_network_http.py)
- [apps/acquisition/tests/unit/test_acq_decoders.py](../../../apps/acquisition/tests/unit/test_acq_decoders.py)
- [apps/acquisition/tests/integration/test_acq_5_protocols_e2e.py](../../../apps/acquisition/tests/integration/test_acq_5_protocols_e2e.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Gotchas

- A push protocol reports freshness differently from a poll protocol; do not reuse poll staleness assumptions.
- Broker or server disconnect must surface as a connection state, not as silence.
