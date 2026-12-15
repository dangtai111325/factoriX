"""Omron FINS read-only driver over FINS/TCP and FINS/UDP.

Only the MEMORY AREA READ (0x0101) and CONTROLLER DATA READ (0x0501) commands are
implemented. No write, fill, transfer or other mutating FINS command is exposed.
FINS/UDP uses policy-approved numeric IPv4 peers only; broadcast and discovery are not used.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import struct
import time
from dataclasses import dataclass
from typing import Any

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import OmronFinsConfig
from factorix_acquisition.aio import bounded
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import DriverHealth, ReadResult, TestConnectionResult, TestStageResult
from factorix_acquisition.mapping import field_address, field_key
from factorix_acquisition.timeutil import now_iso

from ._plc_codec import decode_scalar, plan_contiguous_spans, scalar_size

logger = logging.getLogger(__name__)

_FINS_MAGIC = b"FINS"
_FINS_TCP_CMD_NODE_REQUEST = 0x00000000
_FINS_TCP_CMD_NODE_RESPONSE = 0x00000001
_FINS_TCP_CMD_FRAME_SEND = 0x00000002
_FINS_TCP_CMD_FRAME_SEND_ERROR = 0x00000003
_FINS_TCP_CMD_CONNECTION_CONFIRM = 0x00000006
_FINS_CMD_MEMORY_AREA_READ = 0x0101
_FINS_CMD_CONTROLLER_DATA_READ = 0x0501
_FINS_RESPONSE_ICF = 0x40
_FINS_RESPONSE_ICF_VALUE = 0xC0
_MAX_TCP_LENGTH = 4096
_MAX_UDP_LENGTH = 2010

_TCP_ERROR_NAMES = {
    0x00000000: "normal completion",
    0x00000001: "header is not FINS",
    0x00000002: "data length is too long",
    0x00000003: "command is not supported",
    0x00000020: "all connections are in use",
    0x00000021: "specified node is already connected",
    0x00000022: "access from an unspecified IP address",
    0x00000023: "client FINS node address is out of range",
    0x00000024: "client and server FINS node addresses collide",
    0x00000025: "no client FINS node addresses are available",
}

_END_CODE_NAMES = {
    0x0000: "normal completion",
    0x0401: "undefined command",
    0x0402: "wrong unit model or version",
    0x0501: "destination node is not in the routing table",
    0x0502: "routing table is not registered",
    0x0503: "routing table error",
    0x0504: "maximum relay nodes exceeded",
    0x1001: "command is longer than the maximum length",
    0x1002: "command is shorter than the minimum length",
    0x1003: "item count differs from the actual count",
    0x1004: "incorrect command format",
    0x1005: "incorrect header",
    0x1101: "memory area code is invalid or unavailable",
    0x1102: "access size is wrong",
    0x1103: "first address is inaccessible",
    0x1104: "word range exceeds the accessible area",
    0x1106: "non-existent program number",
    0x1109: "data item size is wrong",
    0x110A: "IOM break function cannot be executed",
    0x110B: "response block is longer than the maximum length",
    0x110C: "incorrect parameter code",
    0x2002: "data is protected",
    0x2101: "specified area is read-only",
    0x2102: "data is protected",
    0x2302: "specified memory does not exist",
    0x2502: "parity or checksum error",
    0x2503: "I/O setting error",
    0x2504: "too many I/O points",
    0x2505: "CPU bus error",
    0x2506: "I/O duplication error",
    0x2507: "I/O bus error",
    0x250F: "memory error",
    0x3001: "access right is held by another device",
    0x4001: "command aborted",
}

# Word-access FINS memory area codes for CS/CJ-compatible PLCs.
_AREA_CODES = {
    "CIO": 0xB0,
    "W": 0xB1,
    "H": 0xB2,
    "A": 0xB3,
    "D": 0x82,
    "EM": 0x98,
}

# Areas supported by each supported PLC profile for MEMORY AREA READ.
_PROFILE_AREAS = {
    "CP": frozenset({"CIO", "W", "H", "A", "D"}),
    "CJ": frozenset({"CIO", "W", "H", "A", "D", "EM"}),
    "CS": frozenset({"CIO", "W", "H", "A", "D", "EM"}),
    "NJ": frozenset({"CIO", "W", "H", "A", "D", "EM"}),
    "NX": frozenset({"CIO", "W", "H", "A", "D", "EM"}),
}


@dataclass(slots=True)
class _FieldPlan:
    index: int
    field_id: str
    native_type: str
    memory_area: str
    start: int
    count: int
    bit_offset: int | None
    string_length: int | None
    word_order: str
    byte_size: int


class _FieldError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _field_id(field: dict[str, Any]) -> str:
    raw = field.get("id")
    if raw not in (None, ""):
        return str(raw)
    return str(field_key(field))


class OmronFinsDriver:
    """Read-only FINS/TCP and FINS/UDP client with one persistent, serialized session."""

    protocol_key = "omron_fins"
    can_write = False

    def __init__(self, config: dict[str, Any], allowlist: list[AllowedEndpoint], credential: str | None = None) -> None:
        try:
            self.config = OmronFinsConfig.model_validate(config)
        except (TypeError, ValueError):
            raise ConnectorError(
                "CONFIG",
                "Invalid Omron FINS configuration; transport must be tcp or udp and "
                "equipment_type must be CP, CJ, CS, NJ or NX.",
            ) from None
        self.credential = credential
        self._allowlist = allowlist
        cfg = self.config
        self.transport = cfg.transport
        self.host = cfg.host
        self.port = cfg.port
        self.equipment_type = cfg.equipment_type
        self.configured_local_node = cfg.local_node
        self.target_node = cfg.target_node
        self.network_no = cfg.network_no
        self.unit_no = cfg.unit_no
        self.max_packet_bytes = cfg.max_packet_bytes
        self.timeout_ms = cfg.timeout_ms
        self.retries = cfg.retries
        self.timeout_s = self.timeout_ms / 1000.0
        self.max_units = max(1, self.max_packet_bytes // 2)

        self.assigned_local_node: int | None = None
        self.server_node: int | None = None
        self.resolved_target_node: int | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._udp_sock: socket.socket | None = None
        self._udp_peer: tuple[str, int] | None = None
        self._connected = False
        self._sid = 0
        self._last_error_code: str | None = None
        self._io_lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_s
        async with self._io_lock:
            try:
                await self._ensure_connected_locked(deadline)
            except ConnectorError as exc:
                self._last_error_code = exc.code
                raise
            self._last_error_code = None

    async def _ensure_connected_locked(self, deadline: float) -> None:
        if self._is_connected():
            return
        self._drop_session()
        try:
            if self.transport == "udp":
                await self._open_udp_locked(deadline)
                await self._controller_data_read_locked(deadline)
                self._connected = True
            else:
                await self._connect_transport(deadline)
                await self._handshake(deadline)
        except asyncio.CancelledError:
            self._drop_session()
            raise
        except ConnectorError:
            self._drop_session()
            raise

    async def _connect_transport(self, deadline: float) -> None:
        if self._writer is not None:
            self._drop_session()
        endpoint = f"{self.host}:{self.port}"
        try:
            remaining = self._remaining(deadline)
            addresses = await bounded(
                asyncio.to_thread(
                    assert_allowed,
                    self.host,
                    self.port,
                    self._allowlist,
                    scheme="fins",
                    transport="tcp",
                ),
                remaining,
            )
        except NetworkPolicyError as exc:
            self._drop_session()
            raise ConnectorError(exc.code, str(exc)) from None
        except ConnectorError:
            self._drop_session()
            raise
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/TCP {endpoint} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        # ``assert_allowed`` returns the numeric addresses that passed the policy. Dial one of
        # those literals directly so the hostname is never resolved a second time (DNS rebinding).
        address = next((item for item in addresses if ":" not in item), addresses[0] if addresses else "")
        if not address:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Cannot connect to Omron FINS/TCP {endpoint}.")
        try:
            remaining = self._remaining(deadline)
            reader, writer = await bounded(asyncio.open_connection(address, self.port), remaining)
        except ConnectorError:
            self._drop_session()
            raise
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/TCP {endpoint} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        except (ConnectionError, OSError) as exc:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Cannot connect to Omron FINS/TCP {endpoint}.") from exc
        self._reader = reader
        self._writer = writer
        self._connected = False

    async def _open_udp_locked(self, deadline: float) -> None:
        if self._udp_sock is not None:
            self._drop_session()
        endpoint = f"{self.host}:{self.port}"
        try:
            remaining = self._remaining(deadline)
            addresses = await bounded(
                asyncio.to_thread(
                    assert_allowed,
                    self.host,
                    self.port,
                    self._allowlist,
                    scheme="fins",
                    transport="udp",
                ),
                remaining,
            )
        except NetworkPolicyError as exc:
            self._drop_session()
            raise ConnectorError(exc.code, str(exc)) from None
        except ConnectorError:
            self._drop_session()
            raise
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/UDP {endpoint} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        # Dial only an IPv4 literal returned by the policy check; never resolve the host again.
        address = next((item for item in addresses if ":" not in item), "")
        if not address:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/UDP requires an approved IPv4 peer for {endpoint}.")
        try:
            peer_ip = ipaddress.IPv4Address(address)
        except ValueError:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/UDP peer {endpoint} did not resolve to IPv4.") from None
        if (
            peer_ip.is_multicast
            or peer_ip.is_unspecified
            or peer_ip.is_reserved
            or peer_ip.packed[-1] == 0xFF
        ):
            self._drop_session()
            raise ConnectorError("BLOCKED", f"Omron FINS/UDP peer {peer_ip} is not a unicast IPv4 endpoint.")
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # Connected UDP: the kernel accepts datagrams only from this validated numeric peer,
            # and SO_BROADCAST is never enabled.
            sock.connect((str(peer_ip), self.port))
            sock.setblocking(False)
            local_ip = ipaddress.IPv4Address(sock.getsockname()[0])
        except (OSError, ConnectionError, ValueError) as exc:
            if sock is not None:
                sock.close()
            self._drop_session()
            raise ConnectorError("NETWORK", f"Cannot connect to Omron FINS/UDP {endpoint}.") from exc
        except asyncio.CancelledError:
            if sock is not None:
                sock.close()
            self._drop_session()
            raise
        target_node = self.target_node if self.target_node is not None else peer_ip.packed[-1]
        local_node = self.configured_local_node if self.configured_local_node is not None else local_ip.packed[-1]
        if not 0 <= target_node <= 254 or not 0 <= local_node <= 254:
            sock.close()
            self._drop_session()
            raise ConnectorError(
                "CONFIG",
                "Cannot derive Omron FINS/UDP node numbers from IPv4; set local_node and target_node explicitly.",
            )
        self._udp_sock = sock
        self._udp_peer = (str(peer_ip), self.port)
        self.assigned_local_node = local_node
        self.resolved_target_node = target_node
        self.server_node = target_node
        self._connected = False

    def _next_sid(self) -> int:
        sid = self._sid
        self._sid = (sid + 1) & 0xFF
        return sid

    async def _handshake(self, deadline: float) -> None:
        requested = 0 if self.configured_local_node is None else self.configured_local_node
        frame = (
            _FINS_MAGIC
            + struct.pack(">III", 12, _FINS_TCP_CMD_NODE_REQUEST, 0)
            + struct.pack(">I", requested)
        )
        await self._send_bytes(frame, deadline)
        command, error, body = await self._read_frame(deadline, max_length=64)
        if command == _FINS_TCP_CMD_FRAME_SEND_ERROR:
            self._tcp_error(error, "node address handshake")
        if command != _FINS_TCP_CMD_NODE_RESPONSE:
            self._protocol_error(f"Unexpected FINS/TCP node handshake command 0x{command:08X}.")
        if error != 0:
            self._tcp_error(error, "node address handshake")
        if len(body) != 8:
            self._protocol_error(f"Invalid FINS/TCP node handshake payload length {len(body)}.")
        assigned, server = struct.unpack(">II", body)
        if assigned > 254 or server > 254:
            self._protocol_error("Omron FINS/TCP node handshake returned a node address outside 0-254.")
        if self.configured_local_node not in (None, 0) and assigned != self.configured_local_node:
            self._protocol_error(
                f"Omron FINS/TCP node handshake assigned client node {assigned}, "
                f"expected configured node {self.configured_local_node}."
            )
        self.assigned_local_node = assigned
        self.server_node = server
        self.resolved_target_node = self.target_node if self.target_node is not None else server
        self._connected = True

    async def close(self) -> None:
        writer = self._writer
        self._drop_session()
        if writer is not None:
            try:
                writer.close()
                await bounded(writer.wait_closed(), 0.5)
            except Exception:  # noqa: BLE001 - closing a broken session must not mask the original error
                logger.debug("Closing Omron FINS/TCP session to %s:%s failed", self.host, self.port, exc_info=True)
        self._last_error_code = None

    async def health(self) -> DriverHealth:
        connected = self._is_connected()
        return DriverHealth(connected=connected, error_code=None if connected else self._last_error_code)

    def _is_connected(self) -> bool:
        if not self._connected:
            return False
        if self.transport == "udp":
            sock = self._udp_sock
            return sock is not None and sock.fileno() >= 0 and self._udp_peer is not None
        if self._reader is None or self._writer is None:
            return False
        try:
            return not self._writer.is_closing() and not self._reader.at_eof()
        except Exception:  # noqa: BLE001 - a broken transport is not connected
            return False

    def _drop_session(self) -> None:
        writer = self._writer
        udp_sock = self._udp_sock
        self._reader = None
        self._writer = None
        self._udp_sock = None
        self._udp_peer = None
        self._connected = False
        self._sid = 0
        self.assigned_local_node = None
        self.server_node = None
        self.resolved_target_node = None
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - cleanup must not mask the original error
                logger.debug("Closing Omron FINS/TCP writer failed", exc_info=True)
        if udp_sock is not None:
            try:
                udp_sock.close()
            except Exception:  # noqa: BLE001 - cleanup must not mask the original error
                logger.debug("Closing Omron FINS/UDP socket failed", exc_info=True)

    # ------------------------------------------------------------------ commissioning

    async def test_connection(self) -> TestConnectionResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_s
        auth_stage = TestStageResult(
            "AUTH",
            "NOT_APPLICABLE",
            0.0,
            f"FINS/{self.transport.upper()} has no authentication.",
        )
        async with self._io_lock:
            if self.transport == "udp":
                return await self._test_connection_udp_locked(deadline, auth_stage)
            if self._is_connected():
                reach = TestStageResult("REACH", "PASSED", 0.0, f"Connected to {self.host}:{self.port}.")
                protocol = TestStageResult(
                    "PROTOCOL",
                    "PASSED",
                    0.0,
                    f"FINS/TCP node handshake completed (client node {self.assigned_local_node}, "
                    f"PLC node {self.server_node}, profile {self.equipment_type}).",
                )
                return TestConnectionResult(stages=(reach, protocol, auth_stage), samples=(), error_code=None)

            self._drop_session()
            started = time.monotonic()
            try:
                await self._connect_transport(deadline)
            except ConnectorError as exc:
                duration = round((time.monotonic() - started) * 1000, 1)
                self._last_error_code = exc.code
                stages = (
                    TestStageResult("REACH", "FAILED", duration, str(exc)),
                    TestStageResult("PROTOCOL", "SKIPPED", 0.0, "TCP connection failed."),
                    auth_stage,
                )
                return TestConnectionResult(stages=stages, samples=(), error_code=exc.code)
            reach_duration = round((time.monotonic() - started) * 1000, 1)
            reach = TestStageResult("REACH", "PASSED", reach_duration, f"Connected to {self.host}:{self.port}.")

            protocol_started = time.monotonic()
            try:
                await self._handshake(deadline)
            except ConnectorError as exc:
                duration = round((time.monotonic() - protocol_started) * 1000, 1)
                self._last_error_code = exc.code
                self._drop_session()
                stages = (
                    reach,
                    TestStageResult("PROTOCOL", "FAILED", duration, str(exc)),
                    auth_stage,
                )
                return TestConnectionResult(stages=stages, samples=(), error_code=exc.code)
            duration = round((time.monotonic() - protocol_started) * 1000, 1)
            self._last_error_code = None
            protocol = TestStageResult(
                "PROTOCOL",
                "PASSED",
                duration,
                f"FINS/TCP node handshake completed (client node {self.assigned_local_node}, "
                f"PLC node {self.server_node}, profile {self.equipment_type}).",
            )
            return TestConnectionResult(stages=(reach, protocol, auth_stage), samples=(), error_code=None)

    async def _test_connection_udp_locked(self, deadline: float, auth_stage: TestStageResult) -> TestConnectionResult:
        if self._is_connected():
            reach = TestStageResult("REACH", "PASSED", 0.0, f"Connected to {self.host}:{self.port} over UDP.")
            protocol = TestStageResult(
                "PROTOCOL",
                "PASSED",
                0.0,
                f"FINS/UDP controller data read completed (client node {self.assigned_local_node}, "
                f"PLC node {self.resolved_target_node}, profile {self.equipment_type}).",
            )
            return TestConnectionResult(stages=(reach, protocol, auth_stage), samples=(), error_code=None)

        self._drop_session()
        started = time.monotonic()
        try:
            await self._open_udp_locked(deadline)
        except ConnectorError as exc:
            duration = round((time.monotonic() - started) * 1000, 1)
            self._last_error_code = exc.code
            stages = (
                TestStageResult("REACH", "FAILED", duration, str(exc)),
                TestStageResult("PROTOCOL", "SKIPPED", 0.0, "UDP peer setup failed."),
                auth_stage,
            )
            return TestConnectionResult(stages=stages, samples=(), error_code=exc.code)
        reach_duration = round((time.monotonic() - started) * 1000, 1)
        reach = TestStageResult("REACH", "PASSED", reach_duration, f"Connected to {self.host}:{self.port} over UDP.")

        protocol_started = time.monotonic()
        try:
            await self._controller_data_read_locked(deadline)
        except ConnectorError as exc:
            duration = round((time.monotonic() - protocol_started) * 1000, 1)
            self._last_error_code = exc.code
            self._drop_session()
            stages = (
                reach,
                TestStageResult("PROTOCOL", "FAILED", duration, str(exc)),
                auth_stage,
            )
            return TestConnectionResult(stages=stages, samples=(), error_code=exc.code)
        self._connected = True
        duration = round((time.monotonic() - protocol_started) * 1000, 1)
        self._last_error_code = None
        protocol = TestStageResult(
            "PROTOCOL",
            "PASSED",
            duration,
            f"FINS/UDP controller data read completed (client node {self.assigned_local_node}, "
            f"PLC node {self.resolved_target_node}, profile {self.equipment_type}).",
        )
        return TestConnectionResult(stages=(reach, protocol, auth_stage), samples=(), error_code=None)

    # ------------------------------------------------------------------ read path

    async def read_batch(
        self,
        fields: list[dict[str, Any]],
        *,
        timeout_ms: int | None = None,
        job_source_config: dict[str, Any] | None = None,
    ) -> list[ReadResult]:
        del job_source_config  # FINS memory reads do not use job-level source options.
        if not fields:
            return []

        results: list[ReadResult | None] = [None] * len(fields)
        plans_by_area: dict[str, list[_FieldPlan]] = {}
        for index, field in enumerate(fields):
            field_id = _field_id(field)
            raw_address = field_address(field)
            checked = validate_address_patch(
                "omron_fins",
                None,
                raw_address,
                data_type=str(field.get("native_datatype") or ""),
            )
            native_hint = str(
                (checked.address or raw_address).get("native_type") or field.get("native_datatype") or "unknown"
            )
            if not checked.ok:
                results[index] = self._bad_result(field_id, native_hint, "ADDRESS")
                continue
            try:
                plan = self._parse_field(index, field_id, checked.address)
            except _FieldError as exc:
                results[index] = self._bad_result(field_id, native_hint, exc.code)
                logger.debug("Omron FINS field %s rejected: %s", field_id, exc)
                continue
            plans_by_area.setdefault(plan.memory_area, []).append(plan)

        if plans_by_area:
            raw_timeout = self.timeout_ms if timeout_ms is None else timeout_ms
            try:
                requested_timeout_ms = int(raw_timeout)
            except (TypeError, ValueError):
                requested_timeout_ms = self.timeout_ms
            if requested_timeout_ms <= 0:
                requested_timeout_ms = self.timeout_ms
            timeout_s = min(max(requested_timeout_ms, 1), 30000) / 1000.0
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_s
            by_index = {plan.index: plan for plans in plans_by_area.values() for plan in plans}

            async with self._io_lock:
                try:
                    await self._ensure_connected_locked(deadline)
                except ConnectorError as exc:
                    self._last_error_code = exc.code
                    raise
                try:
                    for area, plans in plans_by_area.items():
                        area_code = _AREA_CODES[area]
                        spans = [(plan.start, plan.count, plan.index) for plan in plans]
                        blocks = plan_contiguous_spans(spans, self.max_units)
                        for block_start, block_count, items in blocks:
                            await self._read_block_locked(
                                area_code,
                                block_start,
                                block_count,
                                items,
                                by_index,
                                results,
                                deadline,
                            )
                except asyncio.CancelledError:
                    self._drop_session()
                    raise
                except ConnectorError as exc:
                    self._last_error_code = exc.code
                    raise
                else:
                    self._last_error_code = None

        output: list[ReadResult] = []
        for index, result in enumerate(results):
            if result is None:
                field_id = _field_id(fields[index])
                output.append(self._bad_result(field_id, "", "INTERNAL"))
            else:
                output.append(result)
        return output

    def _parse_field(
        self,
        index: int,
        field_id: str,
        address: dict[str, Any],
    ) -> _FieldPlan:
        if not isinstance(address, dict) or not address:
            raise _FieldError("ADDRESS", "Field has no Omron FINS address.")
        native = str(address.get("native_type") or "").strip().lower()
        if not native:
            raise _FieldError("ADDRESS", "Field is missing native_type.")

        area = str(address.get("memory_area") or "").strip().upper()
        if area not in _AREA_CODES:
            raise _FieldError("ADDRESS", f"Unsupported Omron FINS memory area '{area}'.")
        if area not in _PROFILE_AREAS[self.equipment_type]:
            raise _FieldError("ADDRESS", f"Memory area {area} is not supported by profile {self.equipment_type}.")

        word_address = address.get("word_address")
        if isinstance(word_address, bool) or not isinstance(word_address, int) or not 0 <= word_address <= 65535:
            raise _FieldError("ADDRESS", "Omron FINS word_address must be an integer between 0 and 65535.")

        bit_offset = address.get("bit_offset")
        if native == "bool":
            if isinstance(bit_offset, bool) or not isinstance(bit_offset, int) or not 0 <= bit_offset <= 15:
                raise _FieldError("ADDRESS", "A Boolean address requires bit_offset between 0 and 15.")
        elif bit_offset is not None:
            raise _FieldError("ADDRESS", "bit_offset is only valid for Boolean addresses.")

        string_length = address.get("string_length")
        if native == "string":
            if (
                isinstance(string_length, bool)
                or not isinstance(string_length, int)
                or not 1 <= string_length <= 256
            ):
                raise _FieldError("ADDRESS", "A string address requires string_length between 1 and 256.")
        elif string_length is not None:
            raise _FieldError("ADDRESS", "string_length is only valid for string addresses.")

        word_order = str(address.get("word_order") or "ABCD").strip().upper()
        if word_order not in {"ABCD", "CDAB"}:
            raise _FieldError("ADDRESS", "word_order must be ABCD or CDAB.")

        try:
            size = scalar_size(native, string_length if native == "string" else None)
        except (TypeError, ValueError) as exc:
            raise _FieldError("ADDRESS", "Unsupported Omron FINS native datatype.") from exc
        count = max(1, (size + 1) // 2)
        if word_address + count > 0x10000:
            raise _FieldError("ADDRESS", "The configured value exceeds the 16-bit Omron FINS address range.")
        if count > self.max_units:
            raise _FieldError("CONFIG", "The field is larger than max_packet_bytes permits in one read.")
        return _FieldPlan(
            index=index,
            field_id=field_id,
            native_type=native,
            memory_area=area,
            start=word_address,
            count=count,
            bit_offset=bit_offset,
            string_length=string_length,
            word_order=word_order,
            byte_size=size,
        )

    async def _read_block_locked(
        self,
        area_code: int,
        block_start: int,
        block_count: int,
        items: list[tuple[int, int, Any]],
        by_index: dict[int, _FieldPlan],
        results: list[ReadResult | None],
        deadline: float,
    ) -> None:
        try:
            data = await self._request_memory_read_locked(area_code, block_start, block_count, deadline)
        except ConnectorError as exc:
            if exc.code != "FINS_END_CODE":
                raise
            if len(items) == 1:
                start, count, index = items[0]
                plan = by_index[index]
                results[index] = self._bad_result(plan.field_id, plan.native_type, "FINS_END_CODE")
                return
            # A merged read failed with a PLC end code. Retry each configured span so
            # one bad address does not discard the good fields in the same block.
            for start, count, index in items:
                plan = by_index[index]
                try:
                    span_data = await self._request_memory_read_locked(area_code, start, count, deadline)
                except ConnectorError as inner:
                    if inner.code == "FINS_END_CODE":
                        results[index] = self._bad_result(plan.field_id, plan.native_type, "FINS_END_CODE")
                        continue
                    raise
                results[index] = self._decode_field(plan, span_data, 0, now_iso())
            return

        acquired_at = now_iso()
        for start, count, index in items:
            plan = by_index[index]
            results[index] = self._decode_field(plan, data, start - block_start, acquired_at)

    def _decode_field(self, plan: _FieldPlan, block_data: bytes, offset_words: int, acquired_at: str) -> ReadResult:
        byte_offset = offset_words * 2
        if plan.native_type == "bool":
            raw = block_data[byte_offset : byte_offset + 2]
        else:
            raw = block_data[byte_offset : byte_offset + plan.byte_size]
        try:
            value = decode_scalar(
                raw,
                plan.native_type,
                byte_order="big",
                word_order=plan.word_order,
                bit_offset=plan.bit_offset,
                string_length=plan.string_length,
            )
        except (TypeError, ValueError, struct.error):
            return ReadResult(plan.field_id, None, plan.native_type, acquired_at, quality="BAD", error_code="DECODE")
        return ReadResult(plan.field_id, value, plan.native_type, acquired_at, quality="GOOD", error_code=None)

    async def _request_memory_read_locked(
        self,
        area_code: int,
        start: int,
        count: int,
        deadline: float,
    ) -> bytes:
        if self.transport == "udp":
            return await self._udp_memory_read_locked(area_code, start, count, deadline)
        attempts = 1 + self.retries
        last_error: ConnectorError | None = None
        for attempt in range(attempts):
            try:
                await self._ensure_connected_locked(deadline)
                sid = self._next_sid()
                frame = self._build_memory_read_frame(area_code, start, count, sid)
                await self._send_bytes(frame, deadline)
                max_length = max(64, 22 + count * 2)
                command, error, body = await self._read_frame(deadline, max_length=max_length)
                if command == _FINS_TCP_CMD_FRAME_SEND_ERROR:
                    self._tcp_error(error, "frame send")
                if command != _FINS_TCP_CMD_FRAME_SEND:
                    self._protocol_error(f"Unexpected FINS/TCP command 0x{command:08X} in response.")
                if error != 0:
                    self._tcp_error(error, "frame send")
                return self._validate_fins_response(
                    body,
                    command=_FINS_CMD_MEMORY_AREA_READ,
                    sid=sid,
                    expected_data_length=count * 2,
                    end_code_context="MEMORY AREA READ",
                )
            except ConnectorError as exc:
                last_error = exc
                if (
                    exc.code == "NETWORK"
                    and attempt + 1 < attempts
                    and self._time_left(deadline) > 0.05
                ):
                    logger.debug(
                        "Omron FINS/TCP request to %s:%s lost the connection; reconnecting (attempt %s)",
                        self.host,
                        self.port,
                        attempt + 2,
                    )
                    continue
                raise
            except asyncio.CancelledError:
                self._drop_session()
                raise
        if last_error is not None:
            raise last_error
        raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} request failed.")

    async def _udp_memory_read_locked(
        self,
        area_code: int,
        start: int,
        count: int,
        deadline: float,
    ) -> bytes:
        attempts = 1 + self.retries
        last_error: ConnectorError | None = None
        max_length = min(_MAX_UDP_LENGTH, max(64, 14 + count * 2))
        for attempt in range(attempts):
            try:
                await self._ensure_connected_locked(deadline)
                sid = self._next_sid()
                request = self._build_memory_read_fins(area_code, start, count, sid)
                response = await self._udp_exchange_locked(request, deadline, max_length=max_length)
                return self._validate_fins_response(
                    response,
                    request=request,
                    command=_FINS_CMD_MEMORY_AREA_READ,
                    sid=sid,
                    max_length=max_length,
                    expected_data_length=count * 2,
                    end_code_context="MEMORY AREA READ",
                )
            except ConnectorError as exc:
                last_error = exc
                if (
                    exc.code in {"NETWORK", "TIMEOUT"}
                    and attempt + 1 < attempts
                    and self._time_left(deadline) > 0.05
                ):
                    logger.debug(
                        "Omron FINS/UDP request to %s:%s failed; retrying (attempt %s)",
                        self.host,
                        self.port,
                        attempt + 2,
                    )
                    continue
                raise
            except asyncio.CancelledError:
                self._drop_session()
                raise
        if last_error is not None:
            raise last_error
        raise ConnectorError("NETWORK", f"Omron FINS/UDP {self.host}:{self.port} request failed.")

    async def _controller_data_read_locked(self, deadline: float) -> bytes:
        attempts = 1 + self.retries
        last_error: ConnectorError | None = None
        max_length = _MAX_UDP_LENGTH
        for attempt in range(attempts):
            try:
                if self._udp_sock is None:
                    await self._open_udp_locked(deadline)
                sid = self._next_sid()
                request = self._build_fins_request(_FINS_CMD_CONTROLLER_DATA_READ, b"", sid)
                response = await self._udp_exchange_locked(request, deadline, max_length=max_length)
                return self._validate_fins_response(
                    response,
                    request=request,
                    command=_FINS_CMD_CONTROLLER_DATA_READ,
                    sid=sid,
                    max_length=max_length,
                    end_code_context="CONTROLLER DATA READ",
                    require_data=True,
                )
            except ConnectorError as exc:
                last_error = exc
                if (
                    exc.code in {"NETWORK", "TIMEOUT"}
                    and attempt + 1 < attempts
                    and self._time_left(deadline) > 0.05
                ):
                    logger.debug(
                        "Omron FINS/UDP controller data read to %s:%s failed; retrying (attempt %s)",
                        self.host,
                        self.port,
                        attempt + 2,
                    )
                    continue
                raise
            except asyncio.CancelledError:
                self._drop_session()
                raise
        if last_error is not None:
            raise last_error
        raise ConnectorError("NETWORK", f"Omron FINS/UDP {self.host}:{self.port} controller data read failed.")

    def _validate_fins_response(
        self,
        body: bytes,
        *,
        command: int,
        sid: int,
        end_code_context: str,
        request: bytes | None = None,
        max_length: int | None = None,
        expected_data_length: int | None = None,
        require_data: bool = False,
    ) -> bytes:
        if len(body) < 14:
            self._protocol_error(f"Omron FINS response is too short ({len(body)} bytes).")
        if self.transport == "udp":
            limit = _MAX_UDP_LENGTH if max_length is None else min(max_length, _MAX_UDP_LENGTH)
            if len(body) > limit:
                self._protocol_error(f"Omron FINS/UDP response length {len(body)} is outside the permitted range.")
            if body[0] != _FINS_RESPONSE_ICF_VALUE:
                self._protocol_error(f"Omron FINS/UDP response ICF 0x{body[0]:02X} is not a valid response.")
            if body[1] != 0x00:
                self._protocol_error("Omron FINS/UDP response reserved byte is not zero.")
            if request is None or body[3:6] != request[6:9] or body[6:9] != request[3:6]:
                self._protocol_error("Omron FINS/UDP response routing header does not match the request.")
        elif not (body[0] & _FINS_RESPONSE_ICF):
            self._protocol_error("Omron FINS response header is not marked as a response.")
        response_sid = body[9]
        if response_sid != sid:
            self._protocol_error(
                f"Omron FINS SID mismatch (sent {sid}, received {response_sid})."
            )
        response_command = (body[10] << 8) | body[11]
        if response_command != command:
            self._protocol_error(f"Unexpected Omron FINS command 0x{response_command:04X} in response.")
        end_code = (body[12] << 8) | body[13]
        if end_code != 0:
            name = _END_CODE_NAMES.get(end_code)
            suffix = f" ({name})" if name else ""
            raise ConnectorError(
                "FINS_END_CODE",
                f"Omron FINS {end_code_context} failed with end code 0x{end_code:04X}{suffix}.",
            )
        data = body[14:]
        if expected_data_length is not None and len(data) != expected_data_length:
            self._protocol_error(
                f"Omron FINS returned {len(data)} data bytes, expected {expected_data_length}."
            )
        if require_data and not data:
            self._protocol_error(f"Omron FINS {end_code_context} response contained no data.")
        return data

    def _build_fins_request(self, command: int, data: bytes, sid: int) -> bytes:
        target_node = self.resolved_target_node
        if target_node is None:
            target_node = self.target_node if self.target_node is not None else 0
        local_node = self.assigned_local_node
        if local_node is None:
            local_node = self.configured_local_node if self.configured_local_node is not None else 0
        fins = bytearray(12 + len(data))
        fins[0] = 0x80
        fins[1] = 0x00
        fins[2] = 0x02
        fins[3] = self.network_no & 0x7F
        fins[4] = target_node & 0xFF
        fins[5] = self.unit_no & 0xFF
        fins[6] = 0x00
        fins[7] = local_node & 0xFF
        fins[8] = 0x00
        fins[9] = sid & 0xFF
        fins[10] = (command >> 8) & 0xFF
        fins[11] = command & 0xFF
        fins[12:] = data
        return bytes(fins)

    def _build_memory_read_fins(self, area_code: int, start: int, count: int, sid: int) -> bytes:
        if not 0 <= start <= 0xFFFF or not 1 <= count <= 999 or start + count > 0x10000:
            raise ConnectorError("CONFIG", "Omron FINS memory read bounds are invalid.")
        data = struct.pack(">BHBH", area_code & 0xFF, start, 0, count)
        return self._build_fins_request(_FINS_CMD_MEMORY_AREA_READ, data, sid)

    def _build_memory_read_frame(self, area_code: int, start: int, count: int, sid: int) -> bytes:
        fins = self._build_memory_read_fins(area_code, start, count, sid)
        return (
            _FINS_MAGIC
            + struct.pack(">III", 8 + len(fins), _FINS_TCP_CMD_FRAME_SEND, 0)
            + fins
        )

    # ------------------------------------------------------------------ wire helpers

    def _time_left(self, deadline: float) -> float:
        return max(0.0, deadline - asyncio.get_running_loop().time())

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ConnectorError("TIMEOUT", f"Omron FINS/{self.transport.upper()} operation exceeded its deadline.")
        return remaining

    async def _udp_exchange_locked(self, request: bytes, deadline: float, *, max_length: int) -> bytes:
        try:
            remaining = self._remaining(deadline)
            sock = self._udp_sock
            peer = self._udp_peer
            if sock is None or peer is None:
                raise ConnectorError("NETWORK", f"Omron FINS/UDP {self.host}:{self.port} is not connected.")
            limit = min(max_length, _MAX_UDP_LENGTH)
            if len(request) > _MAX_UDP_LENGTH or limit < 14:
                raise ConnectorError("CONFIG", "Omron FINS/UDP frame bounds are invalid.")
            loop = asyncio.get_running_loop()
            await bounded(loop.sock_sendall(sock, request), remaining)
            remaining = self._remaining(deadline)
            data, addr = await bounded(loop.sock_recvfrom(sock, limit + 1), remaining)
        except ConnectorError:
            self._drop_session()
            raise
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/UDP {self.host}:{self.port} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        except (ConnectionError, OSError) as exc:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/UDP {self.host}:{self.port} connection failed.") from exc
        if (addr[0], addr[1]) != peer:
            self._protocol_error(f"Omron FINS/UDP received a datagram from an unexpected peer {addr[0]}:{addr[1]}.")
        if len(data) > limit:
            self._protocol_error(f"Omron FINS/UDP response length {len(data)} is outside the permitted range.")
        return data

    async def _send_bytes(self, data: bytes, deadline: float) -> None:
        try:
            remaining = self._remaining(deadline)
            writer = self._writer
            if writer is None:
                raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} is not connected.")
            writer.write(data)
            await bounded(writer.drain(), remaining)
        except ConnectorError:
            self._drop_session()
            raise
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/TCP {self.host}:{self.port} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        except (ConnectionError, OSError) as exc:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} connection failed.") from exc

    async def _read_exact(self, size: int, deadline: float) -> bytes:
        try:
            remaining = self._remaining(deadline)
            reader = self._reader
            if reader is None:
                raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} is not connected.")
            return await bounded(reader.readexactly(size), remaining)
        except ConnectorError:
            self._drop_session()
            raise
        except asyncio.IncompleteReadError as exc:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} closed the connection.") from exc
        except TimeoutError as exc:
            self._drop_session()
            raise ConnectorError("TIMEOUT", f"Omron FINS/TCP {self.host}:{self.port} did not answer in time.") from exc
        except asyncio.CancelledError:
            self._drop_session()
            raise
        except (ConnectionError, OSError) as exc:
            self._drop_session()
            raise ConnectorError("NETWORK", f"Omron FINS/TCP {self.host}:{self.port} connection failed.") from exc

    async def _read_frame(self, deadline: float, *, max_length: int) -> tuple[int, int, bytes]:
        prefix = await self._read_exact(8, deadline)
        if prefix[:4] != _FINS_MAGIC:
            self._protocol_error("Omron FINS/TCP response did not start with the FINS header.")
        length = struct.unpack(">I", prefix[4:8])[0]
        limit = min(max_length, _MAX_TCP_LENGTH)
        if length < 8 or length > limit:
            self._protocol_error(f"Omron FINS/TCP frame length {length} is outside the permitted range.")
        payload = await self._read_exact(length, deadline)
        command = struct.unpack(">I", payload[0:4])[0]
        error = struct.unpack(">I", payload[4:8])[0]
        return command, error, payload[8:]

    def _protocol_error(self, message: str) -> None:
        self._drop_session()
        raise ConnectorError("PROTOCOL", message)

    def _tcp_error(self, code: int, context: str) -> None:
        name = _TCP_ERROR_NAMES.get(code, "unknown error")
        self._drop_session()
        raise ConnectorError(
            "FINS_TCP_ERROR",
            f"Omron FINS/TCP {context} failed (error 0x{code:08X}: {name}).",
        )

    @staticmethod
    def _bad_result(field_id: str, native_type: str, code: str) -> ReadResult:
        return ReadResult(
            field_id=field_id,
            value=None,
            native_type=native_type,
            acquired_at=now_iso(),
            source_time=None,
            quality="BAD",
            error_code=code,
        )
