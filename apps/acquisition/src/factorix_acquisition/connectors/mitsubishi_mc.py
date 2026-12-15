"""Read-only Mitsubishi MC / SLMP 3E binary client over TCP."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections import defaultdict
from typing import Any

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import MitsubishiMcConfig
from factorix_acquisition.connectors._plc_codec import decode_scalar, plan_contiguous_spans, scalar_size
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import DriverHealth, ReadResult, TestConnectionResult, TestStageResult
from factorix_acquisition.mapping import field_address, field_key
from factorix_acquisition.timeutil import now_iso

__all__ = ["MitsubishiMcDriver"]

_REQUEST_SUBHEADER = b"\x50\x00"
_RESPONSE_SUBHEADER = b"\xd0\x00"
_COMMAND_CPU_MODEL = 0x0101
_COMMAND_BATCH_READ = 0x0401
_SUB_WORD = 0x0000
_SUB_BIT = 0x0001
_MAX_WORD_POINTS = 960
_MAX_BIT_POINTS = 3584
_MAX_RESPONSE_DATA = 4096
_BIT_DEVICES = frozenset({"M", "X", "Y"})
_DEVICE_CODES = {
    "D": 0xA8,
    "M": 0x90,
    "X": 0x9C,
    "Y": 0x9D,
    "W": 0xB4,
    "R": 0xAF,
    "ZR": 0xB0,
}


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


class MitsubishiMcDriver:
    """One persistent read-only MC 3E binary TCP session."""

    can_write = False

    def __init__(self, config: dict[str, Any], allowlist: list[AllowedEndpoint], credential: str | None = None) -> None:
        del credential
        try:
            self.config = MitsubishiMcConfig.model_validate(config)
        except (ValueError, TypeError):
            raise ConnectorError(
                "CONFIG",
                "Invalid Mitsubishi MC configuration; only 3E binary over TCP is supported and plc_series must be Q, L, iQ-F, iQ-L or iQ-R.",
            ) from None
        self._allowlist = allowlist
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_error: str | None = None

    # ------------------------------------------------------------------ session

    def _close_transport_locked(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - closing a broken session must not mask the real error
                pass

    async def _connect_locked(self) -> None:
        if self._writer is not None and not self._writer.is_closing():
            return
        self._close_transport_locked()
        cfg = self.config
        try:
            addresses = await asyncio.to_thread(assert_allowed, cfg.host, cfg.port, self._allowlist, scheme="mc", transport="tcp")
        except NetworkPolicyError as exc:
            self._last_error = exc.code
            raise ConnectorError(exc.code, str(exc)) from None
        # ``assert_allowed`` returns the numeric addresses that passed the policy. Dial one of
        # those literals directly so the hostname is never resolved a second time (DNS rebinding).
        address = next((item for item in addresses if ":" not in item), addresses[0] if addresses else "")
        if not address:
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC TCP {cfg.host}:{cfg.port}.")
        try:
            reader, writer = await asyncio.open_connection(address, cfg.port)
        except asyncio.CancelledError:
            raise
        except (OSError, ConnectionError):
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC TCP {cfg.host}:{cfg.port}.") from None
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        self._reader, self._writer = reader, writer
        self._last_error = None

    async def connect(self) -> None:
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with self._lock:
                    await self._connect_locked()
        except TimeoutError:
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", f"Timed out connecting to Mitsubishi MC TCP {self.config.host}:{self.config.port}.") from None

    async def close(self) -> None:
        async with self._lock:
            writer, self._writer, self._reader = self._writer, None, None
            self._last_error = None
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except (OSError, ConnectionError, RuntimeError):
                pass

    async def health(self) -> DriverHealth:
        connected = self._writer is not None and not self._writer.is_closing()
        return DriverHealth(connected, None if connected else self._last_error)

    # ------------------------------------------------------------------ 3E binary framing

    def _build_frame(self, command: int, subcommand: int, data: bytes) -> bytes:
        cfg = self.config
        body = struct.pack("<HHH", 0, command, subcommand) + data
        return (
            _REQUEST_SUBHEADER
            + bytes((cfg.network_no, cfg.pc_no))
            + struct.pack("<H", cfg.module_io)
            + bytes((cfg.station_no,))
            + struct.pack("<H", len(body))
            + body
        )

    def _validate_response_header(self, header: bytes) -> int:
        cfg = self.config
        if len(header) != 9 or header[:2] != _RESPONSE_SUBHEADER:
            raise ConnectorError("PROTOCOL", "Unexpected Mitsubishi MC 3E response subheader.")
        expected_route = bytes((cfg.network_no, cfg.pc_no)) + struct.pack("<H", cfg.module_io) + bytes((cfg.station_no,))
        if header[2:7] != expected_route:
            raise ConnectorError("PROTOCOL", "Mitsubishi MC 3E response route does not match the request.")
        length = struct.unpack("<H", header[7:9])[0]
        if length < 2 or length > _MAX_RESPONSE_DATA:
            raise ConnectorError("PROTOCOL", "Invalid Mitsubishi MC 3E response data length.")
        return length

    async def _request_locked(self, command: int, subcommand: int, data: bytes, *, expected_length: int | None = None) -> bytes:
        attempts = max(0, min(int(self.config.retries), 5)) + 1
        for attempt in range(attempts):
            try:
                await self._connect_locked()
                reader, writer = self._reader, self._writer
                if reader is None or writer is None:
                    raise ConnectorError("NETWORK", "Mitsubishi MC connection is not available.")
                writer.write(self._build_frame(command, subcommand, data))
                await writer.drain()
                header = await reader.readexactly(9)
                length = self._validate_response_header(header)
                body = await reader.readexactly(length)
            except asyncio.CancelledError:
                self._close_transport_locked()
                raise
            except ConnectorError as exc:
                self._last_error = exc.code
                if exc.code == "NETWORK" and attempt + 1 < attempts:
                    self._close_transport_locked()
                    continue
                if exc.code != "MC_END_CODE":
                    self._close_transport_locked()
                raise
            except asyncio.IncompleteReadError as exc:
                self._close_transport_locked()
                if exc.partial:
                    self._last_error = "PROTOCOL"
                    raise ConnectorError("PROTOCOL", "Incomplete Mitsubishi MC 3E response frame.") from None
                self._last_error = "NETWORK"
                if attempt + 1 < attempts:
                    continue
                raise ConnectorError("NETWORK", "The PLC closed the Mitsubishi MC connection before a response arrived.") from None
            except (OSError, ConnectionError, RuntimeError):
                self._close_transport_locked()
                self._last_error = "NETWORK"
                if attempt + 1 < attempts:
                    continue
                raise ConnectorError("NETWORK", "The Mitsubishi MC connection was interrupted.") from None
            end_code = struct.unpack_from("<H", body, 0)[0]
            if end_code != 0:
                self._last_error = "MC_END_CODE"
                raise ConnectorError("MC_END_CODE", f"Mitsubishi MC returned end code 0x{end_code:04X}.")
            payload = body[2:]
            if expected_length is not None and len(payload) != expected_length:
                self._close_transport_locked()
                self._last_error = "PROTOCOL"
                raise ConnectorError("PROTOCOL", f"Mitsubishi MC returned {len(payload)} data byte(s), expected {expected_length}.")
            self._last_error = None
            return payload
        raise ConnectorError("NETWORK", "The Mitsubishi MC connection failed.")  # pragma: no cover

    async def test_connection(self) -> TestConnectionResult:
        stages: list[TestStageResult] = []
        started = time.monotonic()
        phase_start = started
        phase = "REACH"
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with self._lock:
                    try:
                        await self._connect_locked()
                    except ConnectorError as exc:
                        stages.append(TestStageResult("REACH", "FAILED", _elapsed_ms(started), str(exc)))
                        return TestConnectionResult(tuple(stages), error_code=exc.code)
                    stages.append(
                        TestStageResult(
                            "REACH",
                            "PASSED",
                            _elapsed_ms(started),
                            f"Connected to {self.config.host}:{self.config.port}.",
                        )
                    )
                    phase = "PROTOCOL"
                    phase_start = time.monotonic()
                    try:
                        payload = await self._request_locked(_COMMAND_CPU_MODEL, 0x0000, b"")
                    except ConnectorError as exc:
                        stages.append(TestStageResult("PROTOCOL", "FAILED", _elapsed_ms(phase_start), str(exc)))
                        return TestConnectionResult(tuple(stages), error_code=exc.code)
                    model = ""
                    if len(payload) >= 16:
                        text = payload[:16].decode("ascii", "replace").strip()
                        if text and all(ch.isprintable() for ch in text):
                            model = text
                    detail = "MC 3E CPU model read succeeded" + (f": {model}." if model else ".")
                    stages.append(TestStageResult("PROTOCOL", "PASSED", _elapsed_ms(phase_start), detail))
                    return TestConnectionResult(tuple(stages))
        except TimeoutError:
            self._last_error = "TIMEOUT"
            stages.append(TestStageResult(phase, "FAILED", _elapsed_ms(phase_start), "Mitsubishi MC test timed out."))
            return TestConnectionResult(tuple(stages), error_code="TIMEOUT")

    # ------------------------------------------------------------------ reads

    @staticmethod
    def _read_command_data(device_code: str, start: int, points: int) -> bytes:
        return start.to_bytes(3, "little") + bytes((_DEVICE_CODES[device_code],)) + struct.pack("<H", points)

    async def read_batch(self, fields: list[dict[str, Any]], *, timeout_ms: int, job_source_config: dict[str, Any]) -> list[ReadResult]:
        del job_source_config
        results: list[ReadResult | None] = [None] * len(fields)
        word_groups: dict[str, list[tuple[int, int, Any]]] = defaultdict(list)
        bit_groups: dict[str, list[tuple[int, int, Any]]] = defaultdict(list)
        for index, field in enumerate(fields):
            field_id = str(field.get("id") or field_key(field))
            raw_address = field_address(field)
            checked = validate_address_patch("mitsubishi_mc", None, raw_address, data_type=str(field.get("native_datatype") or ""))
            native_hint = str((checked.address or raw_address).get("native_type") or field.get("native_datatype") or "unknown")
            if not checked.ok:
                results[index] = ReadResult(field_id, None, native_hint, now_iso(), quality="BAD", error_code="ADDRESS")
                continue
            addr = checked.address
            device_code = str(addr.get("device_code") or "")
            native_type = str(addr.get("native_type") or "unknown")
            try:
                device_number = int(addr["device_number"])
            except (KeyError, TypeError, ValueError):
                results[index] = ReadResult(field_id, None, native_type, now_iso(), quality="BAD", error_code="ADDRESS")
                continue
            if device_code not in _DEVICE_CODES or not 0 <= device_number <= 0xFFFFFF:
                results[index] = ReadResult(field_id, None, native_type, now_iso(), quality="BAD", error_code="ADDRESS")
                continue
            if device_code in _BIT_DEVICES:
                if native_type != "bool" or addr.get("bit_offset") is not None:
                    results[index] = ReadResult(field_id, None, native_type, now_iso(), quality="BAD", error_code="ADDRESS")
                    continue
                bit_groups[device_code].append((device_number, 1, (index, field_id, addr)))
                continue
            try:
                if native_type == "bool":
                    bit_offset = addr.get("bit_offset")
                    if bit_offset is None or not 0 <= int(bit_offset) <= 15:
                        raise ValueError("Invalid bit offset.")
                    word_count = 1
                elif native_type == "string":
                    string_length = addr.get("string_length")
                    if string_length is None:
                        raise ValueError("Missing string length.")
                    word_count = (scalar_size("string", int(string_length)) + 1) // 2
                else:
                    if addr.get("bit_offset") is not None:
                        raise ValueError("Bit offset requires bool.")
                    word_count = (scalar_size(native_type) + 1) // 2
                if device_number + word_count - 1 > 0xFFFFFF:
                    raise ValueError("Device range overflows 24-bit address.")
            except (ValueError, TypeError):
                results[index] = ReadResult(field_id, None, native_type, now_iso(), quality="BAD", error_code="ADDRESS")
                continue
            word_groups[device_code].append((device_number, word_count, (index, field_id, addr)))
        if all(result is not None for result in results):
            return [result for result in results if result is not None]
        budget_ms = int(timeout_ms or self.config.timeout_ms)
        timeout_s = max(0.2, min(budget_ms, 30000) / 1000.0)
        try:
            async with asyncio.timeout(timeout_s):
                async with self._lock:
                    await self._read_groups_locked(word_groups, bit_groups, results)
        except TimeoutError:
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "Mitsubishi MC read timed out.") from None
        final: list[ReadResult] = []
        for index, result in enumerate(results):
            if result is None:
                field_id = str(fields[index].get("id") or field_key(fields[index]))
                final.append(ReadResult(field_id, None, "unknown", now_iso(), quality="BAD", error_code="PROTOCOL"))
            else:
                final.append(result)
        return final

    async def _read_groups_locked(
        self,
        word_groups: dict[str, list[tuple[int, int, Any]]],
        bit_groups: dict[str, list[tuple[int, int, Any]]],
        results: list[ReadResult | None],
    ) -> None:
        for device_code in sorted(word_groups):
            for block_start, block_count, items in plan_contiguous_spans(word_groups[device_code], _MAX_WORD_POINTS):
                data = self._read_command_data(device_code, block_start, block_count)
                try:
                    payload = await self._request_locked(_COMMAND_BATCH_READ, _SUB_WORD, data, expected_length=block_count * 2)
                except ConnectorError as exc:
                    if exc.code != "MC_END_CODE":
                        raise
                    at = now_iso()
                    for _start, _count, item in items:
                        index, field_id, addr = item
                        results[index] = ReadResult(
                            field_id, None, str(addr.get("native_type") or "unknown"), at, quality="BAD", error_code="MC_END_CODE"
                        )
                    continue
                for field_start, field_words, item in items:
                    index, field_id, addr = item
                    results[index] = self._decode_word_field(field_id, addr, payload, field_start - block_start, field_words)
        for device_code in sorted(bit_groups):
            for block_start, block_count, items in plan_contiguous_spans(bit_groups[device_code], _MAX_BIT_POINTS):
                data = self._read_command_data(device_code, block_start, block_count)
                try:
                    payload = await self._request_locked(
                        _COMMAND_BATCH_READ, _SUB_BIT, data, expected_length=(block_count + 1) // 2
                    )
                except ConnectorError as exc:
                    if exc.code != "MC_END_CODE":
                        raise
                    at = now_iso()
                    for _start, _count, item in items:
                        index, field_id, addr = item
                        results[index] = ReadResult(
                            field_id, None, str(addr.get("native_type") or "bool"), at, quality="BAD", error_code="MC_END_CODE"
                        )
                    continue
                at = now_iso()
                for field_start, _field_count, item in items:
                    index, field_id, addr = item
                    relative = field_start - block_start
                    byte = payload[relative // 2]
                    bit = ((byte >> 4) & 0x01) if relative % 2 == 0 else (byte & 0x01)
                    results[index] = ReadResult(field_id, bool(bit), str(addr.get("native_type") or "bool"), at, quality="GOOD")

    @staticmethod
    def _decode_word_field(
        field_id: str,
        addr: dict[str, Any],
        payload: bytes,
        offset_words: int,
        width_words: int,
    ) -> ReadResult:
        kind = str(addr.get("native_type") or "uint16")
        at = now_iso()
        raw = payload[offset_words * 2 : (offset_words + width_words) * 2]
        schema_word_order = str(addr.get("word_order") or "ABCD")
        try:
            if kind == "string":
                length = int(addr["string_length"])
                value = decode_scalar(
                    raw[:length],
                    "string",
                    byte_order="little",
                    word_order=schema_word_order,
                    string_length=length,
                )
            elif kind == "bool":
                bit_offset = int(addr["bit_offset"])
                value = decode_scalar(raw, "bool", byte_order="little", bit_offset=bit_offset)
            else:
                # MC puts each 16-bit word on the wire little-endian. Schema ABCD means the
                # upper word is at the lower device number; the codec's CDAB swaps word pairs
                # when byte_order is little.
                codec_word_order = "CDAB" if schema_word_order == "ABCD" else "ABCD"
                value = decode_scalar(raw[: scalar_size(kind)], kind, byte_order="little", word_order=codec_word_order)
            return ReadResult(field_id, value, kind, at, quality="GOOD")
        except (KeyError, TypeError, ValueError, UnicodeError):
            return ReadResult(field_id, None, kind, at, quality="BAD", error_code="DECODE")
