# Modbus TCP connector, read planning and typed decoding

The Modbus TCP/RTU connector: how a request block is planned, how a unit is scheduled, and how raw registers become typed values with quality. This is the domain to read when a Modbus signal is wrong, slow or intermittently missing.

## What it owns

- The connector, its session handling and its error taxonomy.
- The per-endpoint scheduler that serialises units and hands out a request budget.
- Block decoding into engineering values, including the shared read planner used by the job runner.

## Entry points

- [apps/acquisition/src/factorix_acquisition/connectors/modbus.py](../../../apps/acquisition/src/factorix_acquisition/connectors/modbus.py)
- [apps/center/src/factorix/domain/modbus_decode.py](../../../apps/center/src/factorix/domain/modbus_decode.py)

## Where the data lives

- No Modbus data is stored here; decoded observations are handed to the delivery layer.
- Cycle timing and timeout decisions live in the job runner so the connector stays transport-only.

## How to verify

- [apps/acquisition/tests/unit/test_acq_modbus_serial.py](../../../apps/acquisition/tests/unit/test_acq_modbus_serial.py)
- [apps/acquisition/tests/unit/test_acq_decoders.py](../../../apps/acquisition/tests/unit/test_acq_decoders.py)
- [apps/acquisition/tests/unit/test_acq_float32_decimal.py](../../../apps/acquisition/tests/unit/test_acq_float32_decimal.py)
- [apps/acquisition/tests/integration/test_acq_5_protocols_e2e.py](../../../apps/acquisition/tests/integration/test_acq_5_protocols_e2e.py)

## Related flows

- `modbus-timeout` — A Modbus unit stops answering: one timeout per cycle, values degrade to BAD

## Invariants that hold here

- `modbus-budget-excludes-queue-wait` — Modbus budget measures wire time, not scheduling delay

## Gotchas

- Budget is wire time, not wall time. Waiting behind another unit must not eat a unit's budget.
- A timeout discards the session on purpose; reusing a half-read socket produces shifted registers.
- Decoding is shared with the Center, so a change to word order or float layout must be made in one place only.
