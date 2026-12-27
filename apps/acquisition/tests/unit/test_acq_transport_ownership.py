"""Timeout and cancellation boundaries for shared PLC transports."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors import bacnet_ip
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
from tests.simulators.protocol_simulators import bacnet_udp, ethernet_ip_tcp


@asynccontextmanager
async def _driver(protocol):
    simulator = ethernet_ip_tcp if protocol == "eip" else bacnet_udp
    async with simulator() as endpoint:
        host, port = endpoint[:2]
        cfg = {"host": host, "port": port}
        if protocol == "eip":
            driver = EthernetIpDriver(cfg, parse_allowlist([f"{host}:{port}"]))
            address = {"tag_path": "MotorSpeed", "native_type": "real"}
            call, transport, expect = "_read_chunk_locked", "_writer", 18.25
        else:
            cfg.update(local_bind_ip=host, local_device_instance=100, target_device_instance=1234)
            driver = bacnet_ip.BacnetIpDriver(cfg, parse_allowlist([f"udp://{host}:{port}"]))
            address = {
                "object_type": "analog-value", "object_instance": 1,
                "property": "present-value", "native_type": "float32",
            }
            call, transport, expect = "_read_single_into_locked", "_app", 21.25
        try:
            await driver.connect()
            yield driver, [{"id": "val", "address": address}], call, transport, expect
        finally:
            await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["eip", "bacnet"])
@pytest.mark.parametrize("interrupt", ["waiter-timeout", "owner-timeout", "owner-cancel"])
async def test_only_interrupted_owner_discards_transport(protocol, interrupt, monkeypatch):
    async with _driver(protocol) as (driver, fields, call, transport, expected):
        entered, release = asyncio.Event(), asyncio.Event()
        original = getattr(driver, call)
        original_transport = getattr(driver, transport)
        assert original_transport is not None

        async def stall(*args):
            entered.set()
            await release.wait()
            return await original(*args)

        monkeypatch.setattr(driver, call, stall)
        timeout = 200 if interrupt == "owner-timeout" else 4000
        owner = asyncio.create_task(driver.read_batch(fields, timeout_ms=timeout, job_source_config={}))
        try:
            await asyncio.wait_for(entered.wait(), 2.0)
            if interrupt == "waiter-timeout":
                with pytest.raises(ConnectorError) as exc:
                    await driver.read_batch(fields, timeout_ms=200, job_source_config={})
                assert exc.value.code == "TIMEOUT"
                assert "waiting for the shared" in str(exc.value) and "No request was sent" in str(exc.value)
                assert getattr(driver, transport) is original_transport
                assert (await driver.health()).connected
                release.set()
                assert (await owner)[0].value == pytest.approx(expected)
                assert getattr(driver, transport) is original_transport
            else:
                if interrupt == "owner-cancel":
                    owner.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await owner
                else:
                    with pytest.raises(ConnectorError) as exc:
                        await owner
                    assert exc.value.code == "TIMEOUT"
                    assert "read" in str(exc.value) and "waiting for" not in str(exc.value)
                assert getattr(driver, transport) is None
                assert not (await driver.health()).connected
                release.set()
                result = await driver.read_batch(fields, timeout_ms=2000, job_source_config={})
                assert result[0].value == pytest.approx(expected)
                assert getattr(driver, transport) is not original_transport
        finally:
            release.set()
            owner.cancel()
            await asyncio.gather(owner, return_exceptions=True)


@pytest.mark.asyncio
async def test_bacnet_cancel_during_local_bind_closes_partial_app(monkeypatch):
    started = asyncio.Event()
    app = SimpleNamespace(normal=SimpleNamespace(server=SimpleNamespace(local_transport=None)), close=Mock())

    def create(*args):
        started.set()
        return app

    monkeypatch.setattr(bacnet_ip, "NormalApplication", create)
    driver = bacnet_ip.BacnetIpDriver(
        {"host": "127.0.0.1", "local_bind_ip": "127.0.0.1", "local_device_instance": 100},
        parse_allowlist(["udp://127.0.0.1:47808"]),
    )
    monkeypatch.setattr(driver, "_prepare_target_locked", AsyncMock())
    task = asyncio.create_task(driver.connect())
    try:
        await asyncio.wait_for(started.wait(), 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        app.close.assert_called_once()
        assert driver._app is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["eip", "bacnet"])
async def test_shared_transport_timeout_detail_for_commissioning_and_discovery(protocol):
    async with _driver(protocol) as (driver, _, _, transport, _):
        original = getattr(driver, transport)
        driver.config = driver.config.model_copy(update={"timeout_ms": 100})
        async with driver._lock:
            for task in (driver.connect, driver.browse):
                with pytest.raises(ConnectorError, match="waiting for the shared") as failure:
                    await task()
                assert failure.value.code == "TIMEOUT"
            tested = await driver.test_connection()
            assert tested.error_code == "TIMEOUT"
            assert "No request was sent" in tested.stages[0].detail
            assert getattr(driver, transport) is original
            assert (await driver.health()).connected
