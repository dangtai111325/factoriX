# OT simulators, pipeline benchmark and destructive-test guards

The test and simulation harness: pytest configuration, markers, device and broker simulators, load tooling and the guards that stop destructive or integration tests from running by accident.

## What it owns

- Pytest configuration and the default selection of unit, contract and acquisition tests.
- Simulators for OT devices and an MQTT broker.
- Safety guards for destructive operations and integration-only paths.

## Entry points

- [tests/simulators/ot_simulators.py](../../../tests/simulators/ot_simulators.py)
- [tests/simulators/mqtt_broker.py](../../../tests/simulators/mqtt_broker.py)
- [tests/simulators/__main__.py](../../../tests/simulators/__main__.py)
- [tests/load/bench_pipeline.py](../../../tests/load/bench_pipeline.py)
- [tests/integration_guard.py](../../../tests/integration_guard.py)
- [conftest.py](../../../conftest.py)
- [pytest.ini](../../../pytest.ini)

## Where the data lives

- Tests use shared fixtures and fakes under the per-app test trees; integration tests are marked and excluded by default.
- Load tooling is separate from the deterministic suite.

## How to verify

- [tests/simulators/test_simulators.py](../../../tests/simulators/test_simulators.py)
- [tests/safety/test_destructive_guard.py](../../../tests/safety/test_destructive_guard.py)
- [tests/safety/test_integration_guard.py](../../../tests/safety/test_integration_guard.py)
- [apps/center/tests/unit/test_pipeline_bench_smoke.py](../../../apps/center/tests/unit/test_pipeline_bench_smoke.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Gotchas

- Integration tests need real infrastructure and are opt-in; a green default run says nothing about them.
- The safety guard is there to prevent a test from wiping a real deployment. Do not weaken it to make a test pass.
- Only one front-end test exists, so a green suite does not mean the console was exercised.
