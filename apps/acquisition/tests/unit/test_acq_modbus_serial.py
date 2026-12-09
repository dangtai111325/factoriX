"""Modbus endpoint request serialization and cycle budget tests in factorix_acquisition."""

from __future__ import annotations

import asyncio

from factorix.domain.modbus_decode import ReadBlock
from factorix_acquisition.connectors.modbus import ModbusConnector, request_budget_s
from factorix_acquisition.jobs import JobSpec, modbus_cycle_budget_s, read_budget_s


class FakeResponse:
    def __init__(self, count: int) -> None:
        self.registers = [0] * count

    def isError(self) -> bool:  # noqa: N802
        return False


class FakeClient:
    in_flight = 0
    max_in_flight = 0

    def __init__(self, delay: float = 0.02) -> None:
        self.delay = delay
        self.connected = True
        self.closed = 0

    async def connect(self) -> bool:
        self.connected = True
        return True

    def close(self) -> None:
        self.closed += 1
        self.connected = False

    async def read_holding_registers(self, start: int, *, count: int, device_id: int) -> FakeResponse:
        FakeClient.in_flight += 1
        FakeClient.max_in_flight = max(FakeClient.max_in_flight, FakeClient.in_flight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            FakeClient.in_flight -= 1
        return FakeResponse(count)


def _block(unit: int, start: int, count: int = 4) -> ReadBlock:
    return ReadBlock(unit_id=unit, area="holding", function_code=3, start=start, count=count, poll_group="", word_order="big", fields=())


def _connector(client: FakeClient, host: str = "10.0.0.5", port: int = 502) -> ModbusConnector:
    connector = ModbusConnector(host, port, timeout_s=3.0, retries=1)
    connector.client = client  # type: ignore[assignment]
    return connector


async def test_job_and_test_sessions_never_overlap_on_one_device() -> None:
    FakeClient.in_flight = FakeClient.max_in_flight = 0
    job, probe = _connector(FakeClient()), _connector(FakeClient())
    other_device = _connector(FakeClient(), host="10.0.0.6")
    reads = [job.read_raw(_block(unit, 100 * unit)) for unit in range(11, 17)]
    reads += [probe.read_raw(_block(unit, 100 * unit)) for unit in range(11, 17)]
    await asyncio.gather(*reads)
    assert FakeClient.max_in_flight == 1
    FakeClient.in_flight = FakeClient.max_in_flight = 0
    await asyncio.gather(job.read_raw(_block(11, 100)), other_device.read_raw(_block(11, 100)))
    assert FakeClient.max_in_flight == 2


async def test_abandoned_request_closes_the_session() -> None:
    client = FakeClient(delay=1.0)
    connector = _connector(client)
    task = asyncio.create_task(connector.read_raw(_block(15, 2542)))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert client.closed == 1 and not client.connected


async def test_abandoned_request_replaces_the_client_object() -> None:
    client = FakeClient(delay=1.0)
    connector = _connector(client)
    task = asyncio.create_task(connector.read_raw(_block(15, 2542)))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert connector.client is not client


class TimeoutClient(FakeClient):
    async def read_holding_registers(self, start: int, *, count: int, device_id: int) -> FakeResponse:
        from pymodbus.exceptions import ModbusIOException

        raise ModbusIOException("no answer")


async def test_timeout_drops_the_client_so_a_late_reply_cannot_shift_the_next_request() -> None:
    """Regression for the 'request ask for id=X but got id=Y' one-behind loop seen on the appliance."""
    from factorix_acquisition.connectors.errors import ConnectorError

    stale = TimeoutClient()
    connector = _connector(stale)
    try:
        await connector.read_raw(_block(11, 100))
        raise AssertionError("expected a timeout")
    except ConnectorError as exc:
        assert exc.code == "TIMEOUT" if hasattr(exc, "code") else True
    assert stale.closed == 1
    assert connector.client is not stale


class WrongUnitClient(FakeClient):
    """Answers every request with a frame that belongs to a different Modbus unit."""

    async def read_holding_registers(self, start: int, *, count: int, device_id: int) -> FakeResponse:
        response = FakeResponse(count)
        response.dev_id = device_id + 1
        return response


async def test_frame_for_another_unit_resets_the_session() -> None:
    """A late frame from the previous unit must never be decoded as this unit's data."""
    from factorix_acquisition.connectors.errors import ConnectorError

    stale = WrongUnitClient()
    connector = _connector(stale)
    try:
        await connector.read_raw(_block(11, 100))
        raise AssertionError("expected a protocol error")
    except ConnectorError as exc:
        assert exc.code == "PROTOCOL"
    assert stale.closed == 1
    assert connector.client is not stale


async def test_library_retry_loop_is_disabled_on_the_real_client() -> None:
    """pymodbus must not retry internally: its retry reuses a dirty socket and hides the desync."""
    connector = ModbusConnector("10.0.0.5", 502, timeout_s=3.0, retries=2)
    try:
        assert connector.request_budget_s == 9.0
        assert connector.client.ctx.retries == 0
    finally:
        connector.client.close()


def _spec(fields: list[dict], config: dict) -> JobSpec:
    return JobSpec(
        job_id="j", connection_id="c", protocol="modbus_tcp", mode="POLL", interval_ms=1000, timeout_ms=0,
        connection={"config_json": config}, fields=fields, bindings={}, coerce_address={}, fingerprint="", connection_fingerprint="",
    )


def _unit_fields(unit: int, start: int) -> list[dict]:
    return [
        {"id": f"{unit}-status", "address_json": {"unit_id": unit, "offset": start, "native_type": "uint16"}},
        {"id": f"{unit}-ts", "address_json": {"unit_id": unit, "offset": start + 16, "native_type": "uint64", "role": "source_timestamp"}},
    ]


def test_cycle_budget_covers_every_unit_block_with_retries() -> None:
    config = {"host": "10.0.0.5", "port": 502, "unit_id": 11, "timeout_ms": 3000, "retries": 1}
    fields = [f for unit, start in zip(range(11, 17), (100, 710, 1321, 1930, 2542, 3151)) for f in _unit_fields(unit, start)]
    assert request_budget_s(3.0, 1) == 6.0
    assert modbus_cycle_budget_s(fields, config, 3.0) == 37.0
    assert read_budget_s(_spec(fields, config)) == 37.0
    single = modbus_cycle_budget_s(_unit_fields(11, 100), {**config, "retries": 0}, 3.0)
    assert single == 4.0
