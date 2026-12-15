"""Read-only Classic Siemens S7 over ISO-on-TCP."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any

from s7 import AsyncClient
from snap7.type import Area, Parameter

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import SiemensS7Config
from factorix_acquisition.connectors._plc_codec import decode_scalar, plan_contiguous_spans, scalar_size
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import DriverHealth, ReadResult, TestConnectionResult, TestStageResult
from factorix_acquisition.mapping import field_address
from factorix_acquisition.timeutil import now_iso

_AREAS = {"DB": Area.DB, "I": Area.PE, "Q": Area.PA, "M": Area.MK, "T": Area.TM, "C": Area.CT}
_CONNECTION_TYPES = {"PG": 1, "OP": 2, "S7_BASIC": 3}


class SiemensS7Driver:
    def __init__(self, config: dict[str, Any], allowlist: list[AllowedEndpoint], credential: str | None = None) -> None:
        del credential
        try:
            self.config = SiemensS7Config.model_validate(config)
        except ValueError:
            raise ConnectorError("CONFIG", "Invalid Classic S7 configuration; use connection type, rack and slot for the remote TSAP.") from None
        self._allowlist = allowlist
        self._lock = asyncio.Lock()
        self._client: AsyncClient | None = None

    async def _connect(self) -> None:
        if self._client is not None:
            return
        cfg = self.config
        try:
            addresses = await asyncio.to_thread(assert_allowed, cfg.host, cfg.port, self._allowlist, scheme="s7")
        except NetworkPolicyError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        client = AsyncClient()
        connection_type = _CONNECTION_TYPES[cfg.connection_type]
        client.set_connection_type(connection_type)
        if cfg.pdu_size is not None:
            client.set_param(Parameter.PDURequest, cfg.pdu_size)
        if cfg.local_tsap is not None:
            remote = connection_type << 8 | cfg.rack << 5 | cfg.slot
            client.set_connection_params(addresses[0], cfg.local_tsap, remote)
        try:
            await client.connect(addresses[0], cfg.rack, cfg.slot, tcp_port=cfg.port)
        except BaseException as exc:
            await self._disconnect(client)
            if isinstance(exc, asyncio.CancelledError):
                raise
            if not isinstance(exc, Exception):
                raise
            raise ConnectorError("S7_SESSION", "Classic S7 session negotiation failed. Check the PLC endpoint, rack and slot.") from None
        self._client = client

    async def connect(self) -> None:
        async with asyncio.timeout(self.config.timeout_ms / 1000):
            async with self._lock:
                await self._connect()

    @staticmethod
    async def _disconnect(client: AsyncClient) -> None:
        try:
            async with asyncio.timeout(0.5):
                await client.disconnect()
        except Exception:
            pass

    async def _close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await self._disconnect(client)

    async def close(self) -> None:
        async with self._lock:
            await self._close()

    async def health(self) -> DriverHealth:
        return DriverHealth(self._client is not None)

    async def test_connection(self) -> TestConnectionResult:
        started = time.monotonic()
        try:
            await self.connect()
        except (ConnectorError, TimeoutError) as exc:
            code = exc.code if isinstance(exc, ConnectorError) else "TIMEOUT"
            stage = "PROTOCOL" if code == "S7_SESSION" else "REACH"
            detail = str(exc) if isinstance(exc, ConnectorError) else "Classic S7 connection timed out."
            return TestConnectionResult((TestStageResult(stage, "FAILED", (time.monotonic() - started) * 1000, detail),), error_code=code)
        return TestConnectionResult((
            TestStageResult("PROTOCOL", "PASSED", (time.monotonic() - started) * 1000, "Classic S7 session negotiated."),
            TestStageResult("REACH", "PASSED"),
            TestStageResult("AUTH", "NOT_APPLICABLE"),
        ))

    async def read_batch(self, fields: list[dict[str, Any]], *, timeout_ms: int, job_source_config: dict[str, Any]) -> list[ReadResult]:
        del job_source_config
        groups = defaultdict(list)
        results: list[ReadResult] = []
        for field in fields:
            field_id = str(field["id"])
            checked = validate_address_patch("siemens_s7", None, field_address(field), data_type=str(field.get("native_datatype") or ""))
            if not checked.ok:
                results.append(ReadResult(field_id, None, "unknown", now_iso(), quality="BAD", error_code="ADDRESS"))
                continue
            addr = checked.address
            area, db = addr["area"], addr.get("db_number", 0)
            count = scalar_size(addr["native_type"], addr.get("string_length")) + (2 if addr["native_type"] == "string" else 0)
            groups[area, db].append((addr["byte_offset"], count, (field_id, addr)))
        async with asyncio.timeout(max(200, min(timeout_ms, 30000)) / 1000):
            async with self._lock:
                try:
                    await self._connect()
                    client = self._client
                    assert client is not None
                    pdu = min(client.get_pdu_length(), self.config.pdu_size or 960)
                    if pdu < 64:
                        raise ConnectorError("S7_PDU", "The PLC negotiated an unusable PDU size.")
                    max_bytes = pdu - 32
                    for (area, db), spans in groups.items():
                        # Keep timers/counters isolated because the PLC addresses them by element.
                        if area in {"T", "C"}:
                            blocks = [(start, size, [(start, size, payload)]) for start, size, payload in spans]
                        else:
                            blocks = plan_contiguous_spans((span for span in spans if span[1] <= max_bytes), max_bytes)
                            blocks.extend((start, size, [(start, size, payload)]) for start, size, payload in spans if size > max_bytes)
                        for start, count, items in blocks:
                            if count > max_bytes:
                                for _, _, (field_id, addr) in items:
                                    results.append(ReadResult(field_id, None, addr["native_type"], now_iso(), quality="BAD", error_code="S7_PDU"))
                                continue
                            data = await self._read(client, area, db, start, count)
                            for offset, width, (field_id, addr) in items:
                                single = data[offset - start:offset - start + width] if data is not None else await self._read(client, area, db, offset, width) if len(items) > 1 else None
                                results.append(self._decode(field_id, addr, single))
                except BaseException:
                    await self._close()
                    raise
        return results

    @staticmethod
    async def _read(client: AsyncClient, area: str, db: int, start: int, count: int) -> bytes | None:
        try:
            return bytes(await client.read_area(_AREAS[area], db, start, 1 if area in {"T", "C"} else count))
        except (OSError, ConnectionError):
            raise ConnectorError("NETWORK", "The PLC connection was interrupted.") from None
        except Exception:
            if not client.get_connected():
                raise ConnectorError("NETWORK", "The PLC connection was interrupted.") from None
            return None

    @staticmethod
    def _decode(field_id: str, address: dict[str, Any], raw: bytes | None) -> ReadResult:
        kind = address["native_type"]
        at = now_iso()
        if raw is None:
            return ReadResult(field_id, None, kind, at, quality="BAD", error_code="S7_ADDRESS_OR_ACCESS")
        try:
            if kind == "string":
                length = int(address["string_length"])
                if len(raw) != length + 2 or not 0 <= raw[1] <= raw[0] <= length:
                    raise ValueError("Invalid Classic S7 string length.")
                value = raw[2:2 + raw[1]].decode("utf-8")
            else:
                value = decode_scalar(raw, kind, byte_order=address.get("byte_order", "big"), bit_offset=address.get("bit_offset"))
            return ReadResult(field_id, value, kind, at)
        except (ValueError, UnicodeError):
            return ReadResult(field_id, None, kind, at, quality="BAD", error_code="DECODE")
