"""Read-only Mitsubishi MC / SLMP 3E/4E binary/ASCII client over TCP/UDP.

Uses only CPU model read (0x0101) and batch read (0x0401); never issues writes.
UDP is connected to one policy-approved unicast IPv4 peer and never uses broadcast.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import struct
import time
from collections import defaultdict
from typing import Any

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import MitsubishiMcConfig
from factorix_acquisition.aio import bounded
from factorix_acquisition.connectors._plc_codec import decode_scalar, plan_contiguous_spans, scalar_size
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import DriverHealth, ReadResult, TestConnectionResult, TestStageResult
from factorix_acquisition.mapping import field_address, field_key
from factorix_acquisition.timeutil import now_iso

__all__ = ["MitsubishiMcDriver"]

_COMMAND_CPU_MODEL = 0x0101
_COMMAND_BATCH_READ = 0x0401
_SUB_WORD = 0x0000
_SUB_BIT = 0x0001
_MAX_WORD_POINTS = 960
_MAX_BIT_POINTS = 3584
_MAX_RESPONSE_DATA = 4096
_MAX_UDP_DATAGRAM = _MAX_RESPONSE_DATA + 32
_MAX_ASCII_DECIMAL_DEVICE = 999999
_BIT_DEVICES = frozenset({"M", "X", "Y"})
_HEX_DEVICES = frozenset({"X", "Y", "W", "ZR"})
_DEVICE_CODES = {
    "D": 0xA8,
    "M": 0x90,
    "X": 0x9C,
    "Y": 0x9D,
    "W": 0xB4,
    "R": 0xAF,
    "ZR": 0xB0,
}
_ASCII_DEVICE_CODES = {
    "D": "D*",
    "M": "M*",
    "X": "X*",
    "Y": "Y*",
    "W": "W*",
    "R": "R*",
    "ZR": "ZR",
}
_ASCII_HEX = b"0123456789ABCDEFabcdef"


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def _parse_ascii_hex(raw: bytes, size: int, message: str) -> int:
    if len(raw) != size or any(ch not in _ASCII_HEX for ch in raw):
        raise ConnectorError("PROTOCOL", message)
    return int(raw, 16)


class MitsubishiMcDriver:
    """One persistent read-only MC 3E/4E session over TCP or connected UDP."""

    can_write = False

    def __init__(self, config: dict[str, Any], allowlist: list[AllowedEndpoint], credential: str | None = None) -> None:
        del credential
        try:
            self.config = MitsubishiMcConfig.model_validate(config)
        except (ValueError, TypeError):
            raise ConnectorError(
                "CONFIG",
                "Invalid Mitsubishi MC configuration; transport must be tcp or udp, frame 3E or 4E, "
                "encoding binary or ascii, and plc_series must be Q, L, iQ-F, iQ-L or iQ-R.",
            ) from None
        self._allowlist = allowlist
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._udp_sock: socket.socket | None = None
        self._udp_peer: tuple[str, int] | None = None
        self._serial = 0
        self._last_error: str | None = None

    # ------------------------------------------------------------------ session

    def _is_connected_locked(self) -> bool:
        if self.config.transport == "udp":
            return (
                self._udp_sock is not None
                and self._udp_peer is not None
                and self._udp_sock.fileno() >= 0
            )
        return self._writer is not None and not self._writer.is_closing()

    def _close_transport_locked(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        sock, self._udp_sock, self._udp_peer = self._udp_sock, None, None
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - closing a broken session must not mask the real error
                pass
        if sock is not None:
            try:
                sock.close()
            except Exception:  # noqa: BLE001 - closing a broken session must not mask the real error
                pass

    async def _connect_locked(self) -> None:
        if self._is_connected_locked():
            return
        self._close_transport_locked()
        cfg = self.config
        transport = cfg.transport.upper()
        try:
            addresses = await asyncio.to_thread(
                assert_allowed,
                cfg.host,
                cfg.port,
                self._allowlist,
                scheme="mc",
                transport=cfg.transport,
            )
        except NetworkPolicyError as exc:
            self._last_error = exc.code
            raise ConnectorError(exc.code, str(exc)) from None
        if cfg.transport == "udp":
            # Dial only a numeric IPv4 literal returned by the policy check; never resolve again.
            address = next((item for item in addresses if ":" not in item), "")
            if not address:
                self._last_error = "NETWORK"
                raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC UDP {cfg.host}:{cfg.port}.")
            try:
                peer_ip = ipaddress.IPv4Address(address)
            except ValueError:
                self._last_error = "NETWORK"
                raise ConnectorError(
                    "NETWORK", f"Mitsubishi MC UDP requires an approved IPv4 peer for {cfg.host}:{cfg.port}."
                ) from None
            if peer_ip.is_multicast or peer_ip.is_unspecified or peer_ip.is_reserved or peer_ip.packed[-1] == 0xFF:
                self._last_error = "BLOCKED"
                raise ConnectorError("BLOCKED", f"Mitsubishi MC UDP peer {peer_ip} is not a unicast IPv4 endpoint.")
            sock: socket.socket | None = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                # Connected UDP accepts datagrams only from this validated numeric peer.
                # SO_BROADCAST is intentionally never enabled.
                sock.connect((str(peer_ip), cfg.port))
                sock.setblocking(False)
            except asyncio.CancelledError:
                if sock is not None:
                    sock.close()
                raise
            except (OSError, ConnectionError):
                if sock is not None:
                    sock.close()
                self._last_error = "NETWORK"
                raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC UDP {cfg.host}:{cfg.port}.") from None
            self._udp_sock = sock
            self._udp_peer = (str(peer_ip), cfg.port)
            self._last_error = None
            return
        # ``assert_allowed`` returns the numeric addresses that passed the policy. Dial one of
        # those literals directly so the hostname is never resolved a second time (DNS rebinding).
        address = next((item for item in addresses if ":" not in item), addresses[0] if addresses else "")
        if not address:
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC {transport} {cfg.host}:{cfg.port}.")
        try:
            reader, writer = await asyncio.open_connection(address, cfg.port)
        except asyncio.CancelledError:
            raise
        except (OSError, ConnectionError):
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to Mitsubishi MC {transport} {cfg.host}:{cfg.port}.") from None
        sockopt = writer.get_extra_info("socket")
        if sockopt is not None:
            try:
                sockopt.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        self._reader, self._writer = reader, writer
        self._last_error = None

    async def connect(self) -> None:
        cfg = self.config
        try:
            async with asyncio.timeout(cfg.timeout_ms / 1000.0):
                async with self._lock:
                    await self._connect_locked()
        except TimeoutError:
            self._last_error = "TIMEOUT"
            raise ConnectorError(
                "TIMEOUT", f"Timed out connecting to Mitsubishi MC {cfg.transport.upper()} {cfg.host}:{cfg.port}."
            ) from None

    async def close(self) -> None:
        async with self._lock:
            writer, self._writer, self._reader = self._writer, None, None
            sock, self._udp_sock, self._udp_peer = self._udp_sock, None, None
            self._last_error = None
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except (OSError, ConnectionError, RuntimeError):
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    async def health(self) -> DriverHealth:
        connected = self._is_connected_locked()
        return DriverHealth(connected, None if connected else self._last_error)

    # ------------------------------------------------------------------ MC framing

    def _next_serial(self) -> int:
        self._serial = (self._serial + 1) & 0xFFFF
        return self._serial

    def _route_bytes_binary(self) -> bytes:
        cfg = self.config
        return bytes((cfg.network_no, cfg.pc_no)) + struct.pack("<H", cfg.module_io) + bytes((cfg.station_no,))

    def _route_bytes_ascii(self) -> bytes:
        cfg = self.config
        return f"{cfg.network_no:02X}{cfg.pc_no:02X}{cfg.module_io:04X}{cfg.station_no:02X}".encode("ascii")

    def _response_header_length(self) -> int:
        cfg = self.config
        if cfg.encoding == "ascii":
            return 26 if cfg.frame == "4E" else 18
        return 13 if cfg.frame == "4E" else 9

    def _build_frame(self, command: int, subcommand: int, data: bytes) -> tuple[bytes, int | None]:
        cfg = self.config
        if cfg.encoding == "ascii":
            serial = None if cfg.frame == "3E" else self._next_serial()
            body = b"0000" + f"{command:04X}".encode() + f"{subcommand:04X}".encode() + data
            if len(body) > 0xFFFF:
                raise ConnectorError("CONFIG", "Mitsubishi MC request frame is too large.")
            if cfg.frame == "4E":
                header = b"5400" + f"{serial:04X}".encode() + b"0000"
            else:
                header = b"5000"
            return header + self._route_bytes_ascii() + f"{len(body):04X}".encode() + body, serial
        serial = None if cfg.frame == "3E" else self._next_serial()
        body = struct.pack("<HHH", 0, command, subcommand) + data
        if len(body) > 0xFFFF:
            raise ConnectorError("CONFIG", "Mitsubishi MC request frame is too large.")
        if cfg.frame == "4E":
            header = b"\x54\x00" + struct.pack("<H", serial) + b"\x00\x00"
        else:
            header = b"\x50\x00"
        return header + self._route_bytes_binary() + struct.pack("<H", len(body)) + body, serial

    def _validate_response_header(self, header: bytes, serial: int | None) -> int:
        cfg = self.config
        if len(header) != self._response_header_length():
            raise ConnectorError("PROTOCOL", f"Unexpected Mitsubishi MC {cfg.frame} response subheader.")
        if cfg.encoding == "ascii":
            expected_sub = b"D400" if cfg.frame == "4E" else b"D000"
            if header[:4] != expected_sub:
                raise ConnectorError("PROTOCOL", f"Unexpected Mitsubishi MC {cfg.frame} response subheader.")
            offset = 4
            if cfg.frame == "4E":
                response_serial = _parse_ascii_hex(
                    header[offset : offset + 4], 4, "Invalid Mitsubishi MC 4E response serial number."
                )
                if response_serial != serial or header[offset + 4 : offset + 8] != b"0000":
                    raise ConnectorError(
                        "PROTOCOL", "Mitsubishi MC 4E response serial number does not match the request."
                    )
                offset += 8
            route = self._route_bytes_ascii()
            if header[offset : offset + len(route)] != route:
                raise ConnectorError(
                    "PROTOCOL", f"Mitsubishi MC {cfg.frame} response route does not match the request."
                )
            offset += len(route)
            length = _parse_ascii_hex(
                header[offset : offset + 4], 4, f"Invalid Mitsubishi MC {cfg.frame} response data length."
            )
            if length < 4 or length > _MAX_RESPONSE_DATA:
                raise ConnectorError("PROTOCOL", f"Invalid Mitsubishi MC {cfg.frame} response data length.")
            return length
        expected_sub = b"\xd4\x00" if cfg.frame == "4E" else b"\xd0\x00"
        if header[:2] != expected_sub:
            raise ConnectorError("PROTOCOL", f"Unexpected Mitsubishi MC {cfg.frame} response subheader.")
        offset = 2
        if cfg.frame == "4E":
            response_serial = int.from_bytes(header[offset : offset + 2], "little")
            if response_serial != serial or header[offset + 2 : offset + 4] != b"\x00\x00":
                raise ConnectorError(
                    "PROTOCOL", "Mitsubishi MC 4E response serial number does not match the request."
                )
            offset += 4
        route = self._route_bytes_binary()
        if header[offset : offset + len(route)] != route:
            raise ConnectorError(
                "PROTOCOL", f"Mitsubishi MC {cfg.frame} response route does not match the request."
            )
        offset += len(route)
        length = int.from_bytes(header[offset : offset + 2], "little")
        if length < 2 or length > _MAX_RESPONSE_DATA:
            raise ConnectorError("PROTOCOL", f"Invalid Mitsubishi MC {cfg.frame} response data length.")
        return length

    def _parse_response_body(self, body: bytes, expected_length: int | None) -> bytes:
        cfg = self.config
        if cfg.encoding == "ascii":
            if len(body) < 4:
                raise ConnectorError("PROTOCOL", f"Invalid Mitsubishi MC {cfg.frame} response data length.")
            end_code = _parse_ascii_hex(
                body[:4], 4, f"Invalid Mitsubishi MC {cfg.frame} response end code."
            )
            payload = body[4:]
        else:
            if len(body) < 2:
                raise ConnectorError("PROTOCOL", f"Invalid Mitsubishi MC {cfg.frame} response data length.")
            end_code = struct.unpack_from("<H", body, 0)[0]
            payload = body[2:]
        if end_code != 0:
            raise ConnectorError("MC_END_CODE", f"Mitsubishi MC returned end code 0x{end_code:04X}.")
        if expected_length is not None and len(payload) != expected_length:
            raise ConnectorError(
                "PROTOCOL",
                f"Mitsubishi MC returned {len(payload)} data byte(s), expected {expected_length}.",
            )
        return payload

    # ------------------------------------------------------------------ requests

    async def _request_tcp_locked(
        self,
        command: int,
        subcommand: int,
        data: bytes,
        *,
        expected_length: int | None = None,
    ) -> bytes:
        cfg = self.config
        attempts = max(0, min(int(cfg.retries), 5)) + 1
        for attempt in range(attempts):
            try:
                frame, serial = self._build_frame(command, subcommand, data)
                await self._connect_locked()
                reader, writer = self._reader, self._writer
                if reader is None or writer is None:
                    raise ConnectorError("NETWORK", "Mitsubishi MC connection is not available.")
                writer.write(frame)
                await writer.drain()
                header = await reader.readexactly(self._response_header_length())
                length = self._validate_response_header(header, serial)
                body = await reader.readexactly(length)
                payload = self._parse_response_body(body, expected_length)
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
                    raise ConnectorError(
                        "PROTOCOL", f"Incomplete Mitsubishi MC {cfg.frame} response frame."
                    ) from None
                self._last_error = "NETWORK"
                if attempt + 1 < attempts:
                    continue
                raise ConnectorError(
                    "NETWORK", "The PLC closed the Mitsubishi MC connection before a response arrived."
                ) from None
            except (OSError, ConnectionError, RuntimeError):
                self._close_transport_locked()
                self._last_error = "NETWORK"
                if attempt + 1 < attempts:
                    continue
                raise ConnectorError("NETWORK", "The Mitsubishi MC connection was interrupted.") from None
            self._last_error = None
            return payload
        raise ConnectorError("NETWORK", "The Mitsubishi MC connection failed.")  # pragma: no cover

    def _time_left(self, deadline: float) -> float:
        return max(0.0, deadline - asyncio.get_running_loop().time())

    def _remaining(self, deadline: float, transport: str) -> float:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ConnectorError(
                "TIMEOUT",
                f"Mitsubishi MC {transport} {self.config.host}:{self.config.port} operation exceeded its deadline.",
            )
        return remaining

    async def _udp_exchange_locked(self, request: bytes, deadline: float) -> bytes:
        cfg = self.config
        sock, peer = self._udp_sock, self._udp_peer
        if sock is None or peer is None:
            raise ConnectorError("NETWORK", f"Mitsubishi MC UDP {cfg.host}:{cfg.port} is not connected.")
        if len(request) > _MAX_UDP_DATAGRAM:
            raise ConnectorError("CONFIG", "Mitsubishi MC UDP request frame is too large.")
        loop = asyncio.get_running_loop()
        try:
            remaining = self._remaining(deadline, "UDP")
            await bounded(loop.sock_sendall(sock, request), remaining)
            remaining = self._remaining(deadline, "UDP")
            data, addr = await bounded(loop.sock_recvfrom(sock, _MAX_UDP_DATAGRAM + 1), remaining)
        except ConnectorError:
            self._close_transport_locked()
            raise
        except TimeoutError as exc:
            self._close_transport_locked()
            raise ConnectorError(
                "TIMEOUT", f"Mitsubishi MC UDP {cfg.host}:{cfg.port} did not answer in time."
            ) from exc
        except asyncio.CancelledError:
            self._close_transport_locked()
            raise
        except (ConnectionError, OSError) as exc:
            self._close_transport_locked()
            raise ConnectorError("NETWORK", "The Mitsubishi MC UDP connection was interrupted.") from exc
        if (addr[0], addr[1]) != peer:
            self._close_transport_locked()
            raise ConnectorError("PROTOCOL", "Mitsubishi MC UDP received a datagram from an unexpected peer.")
        if len(data) > _MAX_UDP_DATAGRAM:
            self._close_transport_locked()
            raise ConnectorError("PROTOCOL", "Mitsubishi MC UDP response datagram is too large.")
        return data

    def _parse_datagram(self, raw: bytes, serial: int | None, expected_length: int | None) -> bytes:
        cfg = self.config
        header_len = self._response_header_length()
        if len(raw) < header_len:
            raise ConnectorError("PROTOCOL", f"Incomplete Mitsubishi MC {cfg.frame} response frame.")
        length = self._validate_response_header(raw[:header_len], serial)
        if len(raw) != header_len + length:
            raise ConnectorError(
                "PROTOCOL", f"Mitsubishi MC {cfg.frame} UDP response length does not match its header."
            )
        return self._parse_response_body(raw[header_len : header_len + length], expected_length)

    async def _request_udp_locked(
        self,
        command: int,
        subcommand: int,
        data: bytes,
        *,
        expected_length: int | None = None,
        deadline: float | None = None,
    ) -> bytes:
        cfg = self.config
        attempts = max(0, min(int(cfg.retries), 5)) + 1
        if deadline is None:
            deadline = asyncio.get_running_loop().time() + cfg.timeout_ms / 1000.0
        for attempt in range(attempts):
            if self._time_left(deadline) <= 0:
                self._last_error = "TIMEOUT"
                raise ConnectorError(
                    "TIMEOUT",
                    f"Mitsubishi MC UDP {cfg.host}:{cfg.port} operation exceeded its deadline.",
                )
            try:
                frame, serial = self._build_frame(command, subcommand, data)
                await self._connect_locked()
                raw = await self._udp_exchange_locked(frame, deadline)
                payload = self._parse_datagram(raw, serial, expected_length)
            except asyncio.CancelledError:
                self._close_transport_locked()
                raise
            except ConnectorError as exc:
                self._last_error = exc.code
                if exc.code in {"NETWORK", "TIMEOUT"} and attempt + 1 < attempts and self._time_left(deadline) > 0:
                    self._close_transport_locked()
                    continue
                if exc.code != "MC_END_CODE":
                    self._close_transport_locked()
                raise
            self._last_error = None
            return payload
        raise ConnectorError("NETWORK", "The Mitsubishi MC UDP request failed.")  # pragma: no cover

    async def _request_locked(
        self,
        command: int,
        subcommand: int,
        data: bytes,
        *,
        expected_length: int | None = None,
        deadline: float | None = None,
    ) -> bytes:
        if self.config.transport == "udp":
            return await self._request_udp_locked(
                command, subcommand, data, expected_length=expected_length, deadline=deadline
            )
        return await self._request_tcp_locked(command, subcommand, data, expected_length=expected_length)

    # ------------------------------------------------------------------ commissioning

    async def test_connection(self) -> TestConnectionResult:
        cfg = self.config
        stages: list[TestStageResult] = []
        started = time.monotonic()
        phase_start = started
        phase = "REACH"
        timeout_s = cfg.timeout_ms / 1000.0
        deadline = asyncio.get_running_loop().time() + timeout_s
        try:
            async with asyncio.timeout(timeout_s):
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
                            f"Connected to {cfg.host}:{cfg.port}.",
                        )
                    )
                    phase = "PROTOCOL"
                    phase_start = time.monotonic()
                    try:
                        payload = await self._request_locked(
                            _COMMAND_CPU_MODEL, 0x0000, b"", deadline=deadline
                        )
                    except ConnectorError as exc:
                        stages.append(TestStageResult("PROTOCOL", "FAILED", _elapsed_ms(phase_start), str(exc)))
                        return TestConnectionResult(tuple(stages), error_code=exc.code)
                    model = ""
                    if len(payload) >= 16:
                        text = payload[:16].decode("ascii", "replace").strip()
                        if text and all(ch.isprintable() for ch in text):
                            model = text
                    label = f"MC {cfg.frame}" + ("" if cfg.encoding == "binary" else f" {cfg.encoding}")
                    detail = f"{label} CPU model read succeeded" + (f": {model}." if model else ".")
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

    def _device_command_data(self, device_code: str, start: int, points: int) -> bytes:
        if self.config.encoding == "binary":
            return self._read_command_data(device_code, start, points)
        # ASCII uses two-character device codes and the device's official radix:
        # X/Y/W/ZR are hexadecimal; D/M/R are decimal.
        code = _ASCII_DEVICE_CODES[device_code].encode("ascii")
        number = f"{start:06X}" if device_code in _HEX_DEVICES else f"{start:06d}"
        return code + number.encode("ascii") + f"{points:04X}".encode("ascii")

    def _ascii_words_to_raw(self, payload: bytes) -> bytes:
        if len(payload) % 4:
            raise ConnectorError("PROTOCOL", "Mitsubishi MC ASCII word data length is not a multiple of 4.")
        raw = bytearray()
        for offset in range(0, len(payload), 4):
            chunk = payload[offset : offset + 4]
            if any(ch not in _ASCII_HEX for ch in chunk):
                raise ConnectorError("PROTOCOL", "Mitsubishi MC ASCII word data is not hexadecimal.")
            raw += int(chunk, 16).to_bytes(2, "little")
        return bytes(raw)

    def _ascii_bits_to_packed(self, payload: bytes) -> bytes:
        bits: list[int] = []
        for ch in payload:
            if ch == 0x30:
                bits.append(0)
            elif ch == 0x31:
                bits.append(1)
            else:
                raise ConnectorError("PROTOCOL", "Mitsubishi MC ASCII bit data is invalid.")
        if len(bits) % 2:
            bits.append(0)
        return bytes((hi << 4) | lo for hi, lo in zip(bits[::2], bits[1::2]))

    async def read_batch(
        self, fields: list[dict[str, Any]], *, timeout_ms: int, job_source_config: dict[str, Any]
    ) -> list[ReadResult]:
        del job_source_config
        cfg = self.config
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
            if (
                cfg.encoding == "ascii"
                and device_code not in _HEX_DEVICES
                and device_number > _MAX_ASCII_DECIMAL_DEVICE
            ):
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
        budget_ms = int(timeout_ms or cfg.timeout_ms)
        timeout_s = max(0.2, min(budget_ms, 30000) / 1000.0)
        deadline = asyncio.get_running_loop().time() + timeout_s
        try:
            async with asyncio.timeout(timeout_s):
                async with self._lock:
                    await self._read_groups_locked(word_groups, bit_groups, results, deadline)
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
        deadline: float,
    ) -> None:
        cfg = self.config
        for device_code in sorted(word_groups):
            for block_start, block_count, items in plan_contiguous_spans(word_groups[device_code], _MAX_WORD_POINTS):
                data = self._device_command_data(device_code, block_start, block_count)
                expected = block_count * (4 if cfg.encoding == "ascii" else 2)
                try:
                    payload = await self._request_locked(
                        _COMMAND_BATCH_READ, _SUB_WORD, data, expected_length=expected, deadline=deadline
                    )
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
                if cfg.encoding == "ascii":
                    try:
                        payload = self._ascii_words_to_raw(payload)
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        self._close_transport_locked()
                        raise
                for field_start, field_words, item in items:
                    index, field_id, addr = item
                    results[index] = self._decode_word_field(field_id, addr, payload, field_start - block_start, field_words)
        for device_code in sorted(bit_groups):
            for block_start, block_count, items in plan_contiguous_spans(bit_groups[device_code], _MAX_BIT_POINTS):
                data = self._device_command_data(device_code, block_start, block_count)
                expected = block_count if cfg.encoding == "ascii" else (block_count + 1) // 2
                try:
                    payload = await self._request_locked(
                        _COMMAND_BATCH_READ, _SUB_BIT, data, expected_length=expected, deadline=deadline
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
                if cfg.encoding == "ascii":
                    try:
                        payload = self._ascii_bits_to_packed(payload)
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        self._close_transport_locked()
                        raise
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
