"""Read-only EtherNet/IP explicit messaging (CIP) driver for Logix tags and Generic CIP attributes."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from dataclasses import dataclass
from typing import Any

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import EthernetIpConfig
from factorix_acquisition.aio import locked_transport
from factorix_acquisition.connectors._plc_codec import decode_scalar, scalar_size
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import (
    BrowseResult,
    DriverHealth,
    ReadResult,
    TestConnectionResult,
    TestStageResult,
)
from factorix_acquisition.mapping import field_address, field_key
from factorix_acquisition.timeutil import now_iso

__all__ = ["EthernetIpDriver"]

_WAIT_TIMEOUT = "Timed out waiting for the shared EtherNet/IP connection. No request was sent."

_ENCAP = struct.Struct("<HHII8sI")
_REGISTER_SESSION = 0x0065
_SEND_RR_DATA = 0x006F
_SERVICE_GET_ATTRIBUTES_ALL = 0x01
_SERVICE_MULTIPLE_SERVICE = 0x0A
_SERVICE_GET_ATTRIBUTE_SINGLE = 0x0E
_SERVICE_READ_TAG = 0x4C
_SERVICE_UNCONNECTED_SEND = 0x52
_SERVICE_GET_INSTANCE_ATTRIBUTE_LIST = 0x55
_REPLY_FLAG = 0x80
_CIP_STATUS_EMBEDDED_ERROR = 0x1E
_CIP_STATUS_INSUFFICIENT_PACKETS = 0x06
_CPF_NULL_ADDRESS = 0x0000
_CPF_UNCONNECTED_DATA = 0x00B2
_MSG_ROUTER_PATH = bytes((0x20, 0x02, 0x24, 0x01))
_CONNECTION_MANAGER_PATH = bytes((0x20, 0x06, 0x24, 0x01))
_IDENTITY_PATH = bytes((0x20, 0x01, 0x24, 0x01))
_SYMBOL_CLASS_PATH = bytes((0x20, 0x6B))
_IDENTITY_CLASS = 0x01
_IDENTITY_INSTANCE = 0x01
_IDENTITY_BROWSE_ATTRIBUTES = (
    (1, "VendorId", "Vendor ID", "uint16"),
    (2, "DeviceType", "Device Type", "uint16"),
    (3, "ProductCode", "Product Code", "uint16"),
    (5, "Status", "Status", "uint16"),
    (6, "SerialNumber", "Serial Number", "uint32"),
    (7, "ProductName", "Product Name", "string"),
)
_MAX_ENCAP_BODY = 65535
_MAX_MSP_SERVICES = 32
_MAX_BROWSE_PAGES = 32
_MAX_BROWSE_SCAN = 4096

_NATIVE_ALIASES = {
    "bool": "bool",
    "int8": "int8",
    "sint": "int8",
    "uint8": "uint8",
    "usint": "uint8",
    "int16": "int16",
    "int": "int16",
    "uint16": "uint16",
    "uint": "uint16",
    "int32": "int32",
    "dint": "int32",
    "uint32": "uint32",
    "udint": "uint32",
    "int64": "int64",
    "lint": "int64",
    "uint64": "uint64",
    "ulint": "uint64",
    "float32": "float32",
    "real": "float32",
    "float64": "float64",
    "lreal": "float64",
    "string": "string",
}
_SYMBOL_NATIVE_TYPES = {
    0xC1: "bool",
    0xC2: "sint",
    0xC3: "int",
    0xC4: "dint",
    0xC5: "lint",
    0xC6: "usint",
    0xC7: "uint",
    0xC8: "udint",
    0xC9: "ulint",
    0xCA: "real",
    0xCB: "lreal",
    0xD0: "string",
    0xD1: "uint8",
    0xD2: "uint16",
    0xD3: "uint32",
    0xDA: "string",
}


class _FieldReject(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _DecodeReject(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class _ReadItem:
    index: int
    field_id: str
    address: dict[str, Any]
    request: bytes


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def _field_id(field: dict[str, Any]) -> str:
    raw = field.get("id")
    if raw not in (None, ""):
        return str(raw)
    return field_key(field)


def _symbol_segment(name: str) -> bytes:
    encoded = name.encode("ascii")
    if not encoded or len(encoded) > 255:
        raise _FieldReject("ADDRESS", "Each CIP symbolic segment must contain 1 through 255 bytes.")
    return bytes((0x91, len(encoded))) + encoded + (b"\x00" if len(encoded) & 1 else b"")


def _logical_segment(short_code: int, long_code: int, value: int) -> bytes:
    if value <= 0xFF:
        return bytes((short_code, value))
    return bytes((long_code, 0x00)) + struct.pack("<H", value)


def _element_segment(index: int) -> bytes:
    if not 0 <= index <= 0xFFFFFFFF:
        raise _FieldReject("ADDRESS", "CIP array index is outside the 32-bit range.")
    if index < 256:
        return bytes((0x28, index))
    if index <= 0xFFFF:
        return bytes((0x29, 0x00)) + struct.pack("<H", index)
    return bytes((0x2A, 0x00)) + struct.pack("<I", index)


def _split_component(component: str) -> tuple[str, int | None]:
    if not component.endswith("]"):
        return component, None
    base, separator, raw_index = component[:-1].partition("[")
    if not separator or not base or not raw_index.isdigit():
        raise _FieldReject("ADDRESS", "Invalid CIP tag array selector.")
    return base, int(raw_index)


class EthernetIpDriver:
    """One persistent read-only EtherNet/IP TCP explicit messaging session."""

    protocol_key = "ethernet_ip"
    can_write = False

    def __init__(
        self,
        config: dict[str, Any],
        allowlist: list[AllowedEndpoint],
        credential: str | None = None,
    ) -> None:
        del credential
        try:
            self.config = EthernetIpConfig.model_validate(config)
        except (ValueError, TypeError):
            raise ConnectorError(
                "CONFIG",
                "Invalid EtherNet/IP configuration; use TCP explicit messaging, Logix or Generic CIP profile and an optional backplane slot.",
            ) from None
        self._allowlist = allowlist
        self._route_slot: int | None = None
        if self.config.route_path is not None:
            port_text, _, slot_text = self.config.route_path.partition(",")
            if port_text != "1" or not slot_text.isdigit() or not 0 <= int(slot_text) <= 16:
                raise ConnectorError("CONFIG", "Only a local backplane route on port 1, slot 0 through 16 is supported.")
            self._route_slot = int(slot_text)
        elif self.config.cpu_slot is not None:
            if not 0 <= self.config.cpu_slot <= 16:
                raise ConnectorError("CONFIG", "The local backplane CPU slot must be 0 through 16.")
            self._route_slot = self.config.cpu_slot

        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._session: int | None = None
        self._last_error: str | None = None
        self._context_sequence = 0

    # ------------------------------------------------------------------ session

    def _next_context(self) -> bytes:
        self._context_sequence = (self._context_sequence + 1) & 0xFFFFFFFFFFFFFFFF
        return struct.pack("<Q", self._context_sequence)

    def _drop_transport_locked(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        self._session = None
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - cleanup must not mask the real error
                pass

    async def _open_transport_locked(self) -> None:
        if self._writer is not None and not self._writer.is_closing():
            return
        self._drop_transport_locked()
        cfg = self.config
        endpoint = f"{cfg.host}:{cfg.port}"
        try:
            addresses = await asyncio.to_thread(
                assert_allowed,
                cfg.host,
                cfg.port,
                self._allowlist,
                scheme="eip",
                transport="tcp",
            )
        except NetworkPolicyError as exc:
            self._last_error = exc.code
            raise ConnectorError(exc.code, str(exc)) from None
        # ``assert_allowed`` returns the numeric addresses that passed policy. Dial one
        # of those literals directly so the hostname is never resolved a second time.
        address = next((item for item in addresses if ":" not in item), addresses[0] if addresses else "")
        if not address:
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to EtherNet/IP TCP {endpoint}.")
        try:
            reader, writer = await asyncio.open_connection(address, cfg.port)
        except asyncio.CancelledError:
            raise
        except (OSError, ConnectionError):
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot connect to EtherNet/IP TCP {endpoint}.") from None
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        self._reader, self._writer = reader, writer

    async def _encap_exchange_locked(self, command: int, payload: bytes, *, session: int) -> tuple[bytes, int]:
        if len(payload) > _MAX_ENCAP_BODY:
            raise ConnectorError("PROTOCOL", "EtherNet/IP encapsulation request is too large.")
        reader, writer = self._reader, self._writer
        if reader is None or writer is None or writer.is_closing():
            raise ConnectorError("NETWORK", "EtherNet/IP transport is not open.")
        header = _ENCAP.pack(command, len(payload), session, 0, self._next_context(), 0)
        try:
            writer.write(header + payload)
            await writer.drain()
            raw_header = await reader.readexactly(_ENCAP.size)
            response_command, length, response_session, status, _context, options = _ENCAP.unpack(raw_header)
            if response_command != command:
                raise ConnectorError("PROTOCOL", "Unexpected EtherNet/IP encapsulation command in response.")
            if options != 0 or length > _MAX_ENCAP_BODY:
                raise ConnectorError("PROTOCOL", "Invalid EtherNet/IP encapsulation response header.")
            body = await reader.readexactly(length)
        except asyncio.CancelledError:
            raise
        except asyncio.IncompleteReadError as exc:
            if exc.partial:
                raise ConnectorError("PROTOCOL", "Incomplete EtherNet/IP response frame.") from None
            raise ConnectorError("NETWORK", "The EtherNet/IP connection closed before a response arrived.") from None
        except ConnectorError:
            raise
        except (OSError, ConnectionError, RuntimeError):
            raise ConnectorError("NETWORK", "The EtherNet/IP connection was interrupted.") from None
        if status != 0:
            if command == _REGISTER_SESSION:
                raise ConnectorError("EIP_SESSION", f"CIP session registration failed with status 0x{status:08X}.")
            raise ConnectorError("EIP_ENCAP", f"EtherNet/IP encapsulation failed with status 0x{status:08X}.")
        return body, response_session

    async def _register_session_locked(self) -> None:
        body, session = await self._encap_exchange_locked(_REGISTER_SESSION, b"\x01\x00\x00\x00", session=0)
        if len(body) < 4 or session == 0:
            raise ConnectorError("EIP_SESSION", "CIP session registration returned no usable session handle.")
        self._session = session
        self._last_error = None

    async def _connect_locked(self) -> None:
        if (
            self._reader is not None
            and self._writer is not None
            and not self._writer.is_closing()
            and self._session is not None
        ):
            return
        await self._open_transport_locked()
        try:
            if self._session is None:
                await self._register_session_locked()
        except BaseException:
            self._drop_transport_locked()
            raise

    async def connect(self) -> None:
        acquired = False
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with locked_transport(self._lock, self._drop_transport_locked):
                    acquired = True
                    await self._connect_locked()
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", f"Timed out connecting to EtherNet/IP TCP {self.config.host}:{self.config.port}.") from None
        except ConnectorError as exc:
            self._last_error = exc.code
            raise

    async def close(self) -> None:
        async with self._lock:
            writer, self._writer, self._reader = self._writer, None, None
            self._session = None
            self._last_error = None
        if writer is not None:
            try:
                writer.close()
                async with asyncio.timeout(0.5):
                    await writer.wait_closed()
            except Exception:  # noqa: BLE001 - closing a broken session must not mask the original error
                pass

    async def health(self) -> DriverHealth:
        connected = False
        if self._reader is not None and self._writer is not None and self._session is not None:
            try:
                connected = not self._writer.is_closing() and not self._reader.at_eof()
            except Exception:  # noqa: BLE001 - a broken transport is not connected
                connected = False
        return DriverHealth(connected=connected, error_code=None if connected else self._last_error)

    # ------------------------------------------------------------------ CIP framing

    @staticmethod
    def _build_rr_data_body(cip_payload: bytes) -> bytes:
        return (
            struct.pack("<IHH", 0, 0, 2)
            + struct.pack("<HH", _CPF_NULL_ADDRESS, 0)
            + struct.pack("<HH", _CPF_UNCONNECTED_DATA, len(cip_payload))
            + cip_payload
        )

    @staticmethod
    def _extract_cpf_data(body: bytes) -> bytes:
        if len(body) < 8:
            raise ConnectorError("PROTOCOL", "Truncated EtherNet/IP common packet format.")
        interface_handle, _timeout, item_count = struct.unpack_from("<IHH", body, 0)
        if interface_handle != 0 or not 1 <= item_count <= 8:
            raise ConnectorError("PROTOCOL", "Invalid EtherNet/IP common packet format header.")
        pos = 8
        data_item: bytes | None = None
        for _ in range(item_count):
            if pos + 4 > len(body):
                raise ConnectorError("PROTOCOL", "Truncated EtherNet/IP common packet item.")
            item_type, item_length = struct.unpack_from("<HH", body, pos)
            pos += 4
            if item_length > len(body) - pos:
                raise ConnectorError("PROTOCOL", "EtherNet/IP common packet item length exceeds the frame.")
            item = body[pos:pos + item_length]
            pos += item_length
            if item_type == _CPF_UNCONNECTED_DATA:
                data_item = item
        if pos != len(body):
            raise ConnectorError("PROTOCOL", "EtherNet/IP common packet format has trailing bytes.")
        if data_item is None:
            raise ConnectorError("PROTOCOL", "EtherNet/IP response has no unconnected data item.")
        return data_item

    async def _send_rr_once_locked(self, cip_payload: bytes) -> bytes:
        session = self._session
        if session is None:
            raise ConnectorError("NETWORK", "EtherNet/IP session is not registered.")
        body, response_session = await self._encap_exchange_locked(
            _SEND_RR_DATA,
            self._build_rr_data_body(cip_payload),
            session=session,
        )
        if response_session != session:
            raise ConnectorError("EIP_SESSION", "EtherNet/IP response session handle does not match the active session.")
        return self._extract_cpf_data(body)

    async def _send_rr_locked(self, cip_payload: bytes) -> bytes:
        attempts = max(0, min(int(self.config.retries), 5)) + 1
        for attempt in range(attempts):
            try:
                await self._connect_locked()
                reply = await self._send_rr_once_locked(cip_payload)
                self._last_error = None
                return reply
            except asyncio.CancelledError:
                self._drop_transport_locked()
                raise
            except TimeoutError:
                self._last_error = "TIMEOUT"
                self._drop_transport_locked()
                raise
            except ConnectorError as exc:
                self._last_error = exc.code
                if exc.code == "NETWORK" and attempt + 1 < attempts:
                    self._drop_transport_locked()
                    continue
                if exc.code in {"NETWORK", "PROTOCOL", "EIP_SESSION", "EIP_ENCAP"}:
                    self._drop_transport_locked()
                raise
        raise ConnectorError("NETWORK", "EtherNet/IP request failed.")  # pragma: no cover

    @staticmethod
    def _parse_cip_reply(data: bytes) -> tuple[int, int, bytes]:
        if len(data) < 4:
            raise ConnectorError("PROTOCOL", "Truncated CIP response header.")
        service, _reserved, status, additional_words = struct.unpack_from("<BBBB", data, 0)
        header_end = 4 + additional_words * 2
        if header_end > len(data):
            raise ConnectorError("PROTOCOL", "Truncated CIP additional status.")
        return service, status, data[header_end:]

    def _wrap_route(self, request: bytes) -> bytes:
        if self._route_slot is None:
            return request
        if len(request) > 0xFFFF:
            raise ConnectorError("PROTOCOL", "CIP request is too large to route.")
        padded = request + (b"\x00" if len(request) & 1 else b"")
        route_section = bytes((1, 0, 0x01, self._route_slot))
        data = struct.pack("<BBH", 0x0A, 0x05, len(request)) + padded + route_section
        return bytes((_SERVICE_UNCONNECTED_SEND, len(_CONNECTION_MANAGER_PATH) // 2)) + _CONNECTION_MANAGER_PATH + data

    async def _cip_request_locked(self, request: bytes) -> tuple[int, bytes]:
        wrapped = self._wrap_route(request)
        reply = await self._send_rr_locked(wrapped)
        service, status, payload = self._parse_cip_reply(reply)
        if self._route_slot is not None:
            expected_outer = _SERVICE_UNCONNECTED_SEND | _REPLY_FLAG
            if service != expected_outer:
                raise ConnectorError("PROTOCOL", "Unexpected CIP service reply for routed request.")
            if status != 0:
                raise ConnectorError("EIP_ROUTE", f"CIP route path was rejected with status 0x{status:02X}.")
            service, status, payload = self._parse_cip_reply(payload)
        expected_service = request[0] | _REPLY_FLAG
        if service != expected_service:
            raise ConnectorError("PROTOCOL", "Unexpected CIP service reply.")
        return status, payload

    # ------------------------------------------------------------------ commissioning

    async def test_connection(self) -> TestConnectionResult:
        stages: list[TestStageResult] = []
        phase = "REACH"
        phase_start = time.monotonic()
        started = phase_start
        acquired = False
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with locked_transport(self._lock, self._drop_transport_locked):
                    acquired = True
                    try:
                        await self._open_transport_locked()
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        stages.append(TestStageResult("REACH", "FAILED", _elapsed_ms(phase_start), str(exc)))
                        return TestConnectionResult(tuple(stages), error_code=exc.code)
                    stages.append(
                        TestStageResult("REACH", "PASSED", _elapsed_ms(started), f"Connected to {self.config.host}:{self.config.port}.")
                    )
                    phase = "PROTOCOL"
                    phase_start = time.monotonic()
                    try:
                        if self._session is None:
                            await self._register_session_locked()
                        if self.config.target_profile == "generic_cip":
                            detail = await self._generic_identity_probe_locked()
                        else:
                            status, identity = await self._cip_request_locked(
                                bytes((_SERVICE_GET_ATTRIBUTES_ALL, len(_IDENTITY_PATH) // 2)) + _IDENTITY_PATH
                            )
                            if status != 0:
                                raise ConnectorError("EIP_IDENTITY", f"Controller identity request failed with status 0x{status:02X}.")
                            detail = self._identity_detail(identity)
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        self._drop_transport_locked()
                        stages.append(TestStageResult("PROTOCOL", "FAILED", _elapsed_ms(phase_start), str(exc)))
                        return TestConnectionResult(tuple(stages), error_code=exc.code)
                    stages.append(TestStageResult("PROTOCOL", "PASSED", _elapsed_ms(phase_start), detail))
                    stages.append(TestStageResult("AUTH", "NOT_APPLICABLE", 0.0, "EtherNet/IP explicit messaging has no authentication."))
                    self._last_error = None
                    return TestConnectionResult(tuple(stages))
        except TimeoutError:
            if acquired:
                self._last_error = "TIMEOUT"
            detail = "EtherNet/IP test timed out." if acquired else _WAIT_TIMEOUT
            stages.append(TestStageResult(phase, "FAILED", _elapsed_ms(phase_start), detail))
            return TestConnectionResult(tuple(stages), error_code="TIMEOUT")

    def _identity_detail(self, identity: bytes) -> str:
        if len(identity) < 14:
            raise ConnectorError("EIP_IDENTITY", "Controller identity response is too short.")
        vendor_id, device_type, product_code, major, minor, _status, serial = struct.unpack_from("<HHHBBHI", identity, 0)
        product_name = ""
        pos = 14
        if pos < len(identity):
            length = identity[pos]
            if 1 <= length <= len(identity) - pos - 1:
                product_name = identity[pos + 1:pos + 1 + length].decode("utf-8", "replace")
        suffix = f" ({product_name})" if product_name else ""
        route = f" via backplane slot {self._route_slot}" if self._route_slot is not None else " direct"
        return (
            f"CIP session registered{route}; controller identity vendor {vendor_id}, "
            f"device type {device_type}, product {product_code}, revision {major}.{minor}, serial {serial}{suffix}."
        )

    async def _generic_identity_probe_locked(self) -> str:
        status, payload = await self._cip_request_locked(self._identity_request(1))
        if status != 0:
            raise ConnectorError("EIP_IDENTITY", f"Identity vendor probe failed with status 0x{status:02X}.")
        if len(payload) < 2:
            raise ConnectorError("EIP_IDENTITY", "Identity vendor probe returned no vendor ID.")
        vendor_id = struct.unpack_from("<H", payload, 0)[0]
        route = f" via backplane slot {self._route_slot}" if self._route_slot is not None else " direct"
        return f"CIP session registered{route}; Generic CIP identity vendor {vendor_id}."

    # ------------------------------------------------------------------ reads

    @staticmethod
    def _build_object_path(address: dict[str, Any]) -> bytes:
        raw = (address.get("class_id"), address.get("instance_id"), address.get("attribute_id"))
        if any(part is None or isinstance(part, bool) or not isinstance(part, int) for part in raw):
            raise _FieldReject("ADDRESS", "CIP object addressing requires integer Class, Instance and Attribute.")
        class_id, instance_id, attribute_id = raw
        if not 1 <= class_id <= 0xFFFF or not 0 <= instance_id <= 0xFFFF or not 1 <= attribute_id <= 0xFFFF:
            raise _FieldReject("ADDRESS", "CIP Class, Instance and Attribute must fit unsigned 16-bit segments.")
        path = (
            _logical_segment(0x20, 0x21, class_id)
            + _logical_segment(0x24, 0x25, instance_id)
            + _logical_segment(0x30, 0x31, attribute_id)
        )
        if len(path) % 2 or len(path) // 2 > 255:
            raise _FieldReject("ADDRESS", "CIP object path exceeds the 255-word EPATH limit.")
        return path

    @staticmethod
    def _build_get_attribute_request(address: dict[str, Any]) -> bytes:
        path = EthernetIpDriver._build_object_path(address)
        return bytes((_SERVICE_GET_ATTRIBUTE_SINGLE, len(path) // 2)) + path

    @staticmethod
    def _identity_request(attribute_id: int) -> bytes:
        path = EthernetIpDriver._build_object_path({
            "class_id": _IDENTITY_CLASS,
            "instance_id": _IDENTITY_INSTANCE,
            "attribute_id": attribute_id,
        })
        return bytes((_SERVICE_GET_ATTRIBUTE_SINGLE, len(path) // 2)) + path

    @staticmethod
    def _build_tag_path(address: dict[str, Any]) -> bytes:
        tag_path = str(address.get("tag_path") or "").strip()
        if not tag_path:
            raise _FieldReject("ADDRESS", "Missing Logix tag path.")
        if tag_path.startswith("Program:"):
            program, separator, remainder = tag_path.partition(".")
            if not separator or not remainder:
                raise _FieldReject("ADDRESS", "Program-scoped tags require Program:Name.Tag.")
            raw_components = [program] + remainder.split(".")
        else:
            raw_components = tag_path.split(".")
        components = [_split_component(component) for component in raw_components]
        array_index = address.get("array_index")
        if array_index is not None:
            base, inline = components[-1]
            if inline is not None:
                raise _FieldReject("ADDRESS", "Use either an inline array index or the array_index field, not both.")
            components[-1] = (base, int(array_index))
        path = bytearray()
        for name, index in components:
            path += _symbol_segment(name)
            if index is not None:
                path += _element_segment(index)
        if not path or len(path) % 2 or len(path) // 2 > 255:
            raise _FieldReject("ADDRESS", "CIP request path exceeds the 255-word EPATH limit.")
        return bytes(path)

    @staticmethod
    def _build_read_tag_request(address: dict[str, Any]) -> bytes:
        path = EthernetIpDriver._build_tag_path(address)
        return bytes((_SERVICE_READ_TAG, len(path) // 2)) + path + struct.pack("<H", 1)

    @staticmethod
    def _result_native_type(address: dict[str, Any]) -> str:
        if address.get("bit_offset") is not None:
            return "bool"
        return str(address.get("native_type") or "unknown")

    @staticmethod
    def _bad_result(field_id: str, native_type: str, code: str) -> ReadResult:
        return ReadResult(field_id, None, native_type, now_iso(), quality="BAD", error_code=code)

    def _plan_chunks(self, items: list[_ReadItem]) -> list[list[_ReadItem]]:
        chunks: list[list[_ReadItem]] = []
        current: list[_ReadItem] = []
        for item in items:
            if len(current) >= _MAX_MSP_SERVICES:
                chunks.append(current)
                current = []
            if not current:
                current = [item]
                continue
            candidate = current + [item]
            if len(candidate) <= _MAX_MSP_SERVICES and self._msp_size(candidate) <= self.config.max_packet_bytes:
                current = candidate
            else:
                chunks.append(current)
                current = [item]
        if current:
            chunks.append(current)
        return chunks

    @staticmethod
    def _msp_size(items: list[_ReadItem]) -> int:
        return 8 + 2 * len(items) + sum(len(item.request) for item in items)

    @staticmethod
    def _build_msp_request(items: list[_ReadItem]) -> bytes:
        count = len(items)
        offset = 2 + 2 * count
        offsets: list[int] = []
        for item in items:
            offsets.append(offset)
            offset += len(item.request)
        data = struct.pack("<H", count) + struct.pack(f"<{count}H", *offsets) + b"".join(item.request for item in items)
        return bytes((_SERVICE_MULTIPLE_SERVICE, len(_MSG_ROUTER_PATH) // 2)) + _MSG_ROUTER_PATH + data

    async def read_batch(
        self,
        fields: list[dict[str, Any]],
        *,
        timeout_ms: int,
        job_source_config: dict[str, Any],
    ) -> list[ReadResult]:
        del job_source_config
        if not fields:
            return []
        results: list[ReadResult | None] = [None] * len(fields)
        valid: list[_ReadItem] = []
        for index, field in enumerate(fields):
            field_id = _field_id(field)
            raw_address = field_address(field)
            checked = validate_address_patch(
                "ethernet_ip",
                None,
                raw_address,
                data_type=str(field.get("native_datatype") or ""),
            )
            native_hint = str(
                (checked.address or raw_address).get("native_type") or field.get("native_datatype") or "unknown"
            )
            if not checked.ok:
                results[index] = ReadResult(field_id, None, native_hint, now_iso(), quality="BAD", error_code="ADDRESS")
                continue
            address = checked.address
            native = str(address.get("native_type") or "").strip().lower()
            if native not in _NATIVE_ALIASES:
                results[index] = self._bad_result(field_id, self._result_native_type(address), "ADDRESS")
                continue
            expected_mode = "cip_object" if self.config.target_profile == "generic_cip" else "tag"
            if str(address.get("address_mode") or "tag") != expected_mode:
                results[index] = self._bad_result(field_id, self._result_native_type(address), "ADDRESS")
                continue
            try:
                request = (
                    self._build_get_attribute_request(address)
                    if expected_mode == "cip_object"
                    else self._build_read_tag_request(address)
                )
            except (_FieldReject, TypeError, ValueError):
                results[index] = self._bad_result(field_id, self._result_native_type(address), "ADDRESS")
                continue
            if len(request) > self.config.max_packet_bytes:
                results[index] = self._bad_result(field_id, self._result_native_type(address), "CONFIG")
                continue
            valid.append(_ReadItem(index, field_id, address, request))
        if not valid:
            return [row for row in results if row is not None]

        raw_timeout = timeout_ms if timeout_ms not in (None, 0) else self.config.timeout_ms
        try:
            requested_timeout_ms = int(raw_timeout)
        except (TypeError, ValueError):
            requested_timeout_ms = self.config.timeout_ms
        if requested_timeout_ms <= 0:
            requested_timeout_ms = self.config.timeout_ms
        timeout_s = max(0.2, min(requested_timeout_ms, 30000) / 1000.0)
        acquired = False
        try:
            async with asyncio.timeout(timeout_s):
                async with locked_transport(self._lock, self._drop_transport_locked):
                    acquired = True
                    await self._connect_locked()
                    if self.config.target_profile == "generic_cip":
                        for item in valid:
                            status, data = await self._cip_request_locked(item.request)
                            results[item.index] = self._decode_read_reply(item.field_id, item.address, status, data)
                    else:
                        for chunk in self._plan_chunks(valid):
                            await self._read_chunk_locked(chunk, results)
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "EtherNet/IP read timed out.") from None
        except ConnectorError as exc:
            self._last_error = exc.code
            raise
        self._last_error = None
        output: list[ReadResult] = []
        for index, result in enumerate(results):
            if result is None:
                output.append(self._bad_result(_field_id(fields[index]), "unknown", "PROTOCOL"))
            else:
                output.append(result)
        return output

    async def _read_chunk_locked(self, chunk: list[_ReadItem], results: list[ReadResult | None]) -> None:
        if len(chunk) == 1:
            item = chunk[0]
            status, data = await self._cip_request_locked(item.request)
            results[item.index] = self._decode_read_reply(item.field_id, item.address, status, data)
            return
        msp = self._build_msp_request(chunk)
        status, data = await self._cip_request_locked(msp)
        if status not in (0, _CIP_STATUS_EMBEDDED_ERROR):
            for item in chunk:
                item_status, item_data = await self._cip_request_locked(item.request)
                results[item.index] = self._decode_read_reply(item.field_id, item.address, item_status, item_data)
            return
        subreplies = self._parse_msp_replies(data, len(chunk))
        for item, segment in zip(chunk, subreplies):
            service, sub_status, sub_data = self._parse_cip_reply(segment)
            if service != (_SERVICE_READ_TAG | _REPLY_FLAG):
                raise ConnectorError("PROTOCOL", "Unexpected CIP service reply inside a multiple service packet.")
            results[item.index] = self._decode_read_reply(item.field_id, item.address, sub_status, sub_data)

    @staticmethod
    def _parse_msp_replies(data: bytes, expected_count: int) -> list[bytes]:
        if expected_count < 1 or len(data) < 2 + 2 * expected_count:
            raise ConnectorError("PROTOCOL", "Truncated CIP multiple service packet reply.")
        count = struct.unpack_from("<H", data, 0)[0]
        if count != expected_count:
            raise ConnectorError("PROTOCOL", "CIP multiple service packet reply count does not match the request.")
        offsets = struct.unpack_from(f"<{count}H", data, 2)
        minimum = 2 + 2 * count
        segments: list[bytes] = []
        for index, start in enumerate(offsets):
            end = offsets[index + 1] if index + 1 < count else len(data)
            if start < minimum or end < start or end > len(data):
                raise ConnectorError("PROTOCOL", "Invalid CIP multiple service packet offset table.")
            segments.append(data[start:end])
        return segments

    def _decode_read_reply(self, field_id: str, address: dict[str, Any], status: int, data: bytes) -> ReadResult:
        native = self._result_native_type(address)
        if status != 0:
            return self._bad_result(field_id, native, "EIP_CIP_STATUS")
        acquired_at = now_iso()
        try:
            if address.get("address_mode") == "cip_object":
                value = self._decode_attribute_value(address, data)
            else:
                if len(data) < 2:
                    raise _DecodeReject("DECODE", "Read Tag reply is missing the data type.")
                type_code = data[0]
                payload = data[2:]
                value = self._decode_value(address, type_code, payload)
            return ReadResult(field_id, value, native, acquired_at, quality="GOOD", error_code=None)
        except _DecodeReject as exc:
            return ReadResult(field_id, None, native, acquired_at, quality="BAD", error_code=exc.code)
        except (ValueError, TypeError, struct.error, UnicodeError):
            return ReadResult(field_id, None, native, acquired_at, quality="BAD", error_code="DECODE")

    @staticmethod
    def _decode_value(address: dict[str, Any], type_code: int, payload: bytes) -> bool | int | float | str:
        kind = str(address.get("native_type") or "").strip().lower()
        canonical = _NATIVE_ALIASES.get(kind)
        if canonical is None:
            raise _DecodeReject("DECODE", "Unsupported configured datatype.")
        bit_offset = address.get("bit_offset")

        if type_code == 0xA0:
            if canonical != "string":
                raise _DecodeReject("UNSUPPORTED", "Structure/UDT tags are not supported by this scalar driver.")
            if len(payload) < 6:
                raise _DecodeReject("DECODE", "Truncated Logix STRING value.")
            handle = struct.unpack_from("<H", payload, 0)[0]
            if handle != 0x0FCE:
                raise _DecodeReject("UNSUPPORTED", "Unsupported structure handle in string tag.")
            length = struct.unpack_from("<I", payload, 2)[0]
            if length > len(payload) - 6:
                raise _DecodeReject("DECODE", "Logix STRING length exceeds the returned data.")
            raw_text = payload[6:6 + length].split(b"\x00", 1)[0]
            return raw_text.decode("utf-8")

        if bit_offset is not None:
            bit = int(bit_offset)
            if canonical == "bool":
                raw_kind = {
                    0xC2: "int8", 0xC3: "int16", 0xC4: "int32", 0xC5: "int64",
                    0xC6: "uint8", 0xC7: "uint16", 0xC8: "uint32", 0xC9: "uint64",
                    0xD1: "uint8", 0xD2: "uint16", 0xD3: "uint32",
                }.get(type_code, "bool")
            else:
                raw_kind = canonical
            if raw_kind in {"string", "float32", "float64"}:
                raise _DecodeReject("ADDRESS", "Bit selection requires an integer tag.")
            size = scalar_size(raw_kind)
            if len(payload) < size or (raw_kind == "bool" and bit > 0):
                raise _DecodeReject("DECODE", "Returned value is too short for the configured bit selector.")
            raw_value = decode_scalar(payload[:size], raw_kind, byte_order="little", bit_offset=0 if raw_kind == "bool" else None)
            integer = int(bool(raw_value)) if raw_kind == "bool" else int(raw_value)
            if bit >= size * 8:
                raise _DecodeReject("DECODE", "Bit offset is outside the returned integer.")
            return bool((integer >> bit) & 1)

        if canonical == "string":
            if type_code == 0xDA:
                if not payload:
                    raise _DecodeReject("DECODE", "Truncated SHORT_STRING value.")
                length = payload[0]
                if length > len(payload) - 1:
                    raise _DecodeReject("DECODE", "SHORT_STRING length exceeds the returned data.")
                return payload[1:1 + length].split(b"\x00", 1)[0].decode("utf-8")
            if type_code == 0xD0:
                if len(payload) < 2:
                    raise _DecodeReject("DECODE", "Truncated STRING value.")
                length = struct.unpack_from("<H", payload, 0)[0]
                if length > len(payload) - 2:
                    raise _DecodeReject("DECODE", "STRING length exceeds the returned data.")
                return payload[2:2 + length].split(b"\x00", 1)[0].decode("utf-8")
            raise _DecodeReject("UNSUPPORTED", "Tag is not a Logix STRING value.")

        size = scalar_size(canonical)
        if len(payload) < size:
            raise _DecodeReject("DECODE", "Returned CIP value is shorter than the configured datatype.")
        return decode_scalar(payload[:size], canonical, byte_order="little")

    @staticmethod
    def _decode_attribute_value(address: dict[str, Any], payload: bytes) -> bool | int | float | str:
        kind = str(address.get("native_type") or "").strip().lower()
        canonical = _NATIVE_ALIASES.get(kind)
        if canonical is None:
            raise _DecodeReject("DECODE", "Unsupported configured datatype.")
        raw_offset = address.get("byte_offset")
        if raw_offset is None:
            offset = 0
        elif isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or not 0 <= raw_offset <= 4096:
            raise _DecodeReject("ADDRESS", "Byte offset is outside the permitted attribute range.")
        else:
            offset = raw_offset
        bit_offset = address.get("bit_offset")
        if bit_offset is not None and (
            isinstance(bit_offset, bool) or not isinstance(bit_offset, int) or not 0 <= bit_offset <= 63
        ):
            raise _DecodeReject("ADDRESS", "Bit offset is outside the permitted range.")
        if canonical == "string":
            if bit_offset is not None:
                raise _DecodeReject("ADDRESS", "A bit selector requires an integer attribute.")
            string_length = address.get("string_length")
            if string_length is not None:
                if isinstance(string_length, bool) or not isinstance(string_length, int) or not 1 <= string_length <= 256:
                    raise _DecodeReject("ADDRESS", "String length is outside the permitted range.")
                if offset + string_length > len(payload):
                    raise _DecodeReject("DECODE", "Fixed-length string exceeds the returned attribute data.")
                raw_text = payload[offset:offset + string_length].split(b"\x00", 1)[0]
                return raw_text.decode("utf-8")
            if offset >= len(payload):
                raise _DecodeReject("DECODE", "Truncated SHORT_STRING attribute.")
            length = payload[offset]
            if length > len(payload) - offset - 1:
                raise _DecodeReject("DECODE", "SHORT_STRING length exceeds the returned attribute data.")
            raw_text = payload[offset + 1:offset + 1 + length].split(b"\x00", 1)[0]
            return raw_text.decode("utf-8")
        if bit_offset is not None and canonical in {"float32", "float64"}:
            raise _DecodeReject("ADDRESS", "A bit selector requires an integer attribute.")
        size = scalar_size(canonical)
        if offset + size > len(payload):
            raise _DecodeReject("DECODE", "Returned attribute is shorter than the configured offset and datatype.")
        raw = payload[offset:offset + size]
        if bit_offset is not None:
            bit = int(bit_offset)
            if bit >= size * 8:
                raise _DecodeReject("DECODE", "Bit offset is outside the configured datatype width.")
            integer = int(raw[0]) if canonical == "bool" else int(decode_scalar(raw, canonical, byte_order="little"))
            return bool((integer >> bit) & 1)
        return decode_scalar(raw, canonical, byte_order="little")

    # ------------------------------------------------------------------ browse

    @staticmethod
    def _build_browse_request(start_instance: int) -> bytes:
        if start_instance < 0:
            raise ConnectorError("PROTOCOL", "Invalid symbol browse instance.")
        if start_instance < 256:
            instance_segment = bytes((0x24, start_instance))
        elif start_instance <= 0xFFFF:
            instance_segment = b"\x25" + struct.pack("<H", start_instance)
        else:
            instance_segment = b"\x26" + struct.pack("<I", start_instance)
        path = _SYMBOL_CLASS_PATH + instance_segment
        data = struct.pack("<HHH", 2, 1, 2)
        return bytes((_SERVICE_GET_INSTANCE_ATTRIBUTE_LIST, len(path) // 2)) + path + data

    @staticmethod
    def _parse_browse_entries(data: bytes) -> list[tuple[int, str, int]]:
        entries: list[tuple[int, str, int]] = []
        pos = 0
        while pos < len(data):
            if len(data) - pos < 8:
                raise ConnectorError("PROTOCOL", "Truncated Symbol Object attribute list.")
            instance, length = struct.unpack_from("<IH", data, pos)
            pos += 6
            if length > 1024 or length > len(data) - pos - 2:
                raise ConnectorError("PROTOCOL", "Invalid Symbol Object tag name length.")
            name = data[pos:pos + length].decode("utf-8", "replace")
            pos += length
            symbol_type = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            if not name or any(ord(ch) < 32 for ch in name):
                raise ConnectorError("PROTOCOL", "Invalid Symbol Object tag name.")
            entries.append((instance, name, symbol_type))
        return entries

    async def _browse_generic(self, wanted: str, limit: int) -> BrowseResult:
        matches: list[dict[str, Any]] = []
        truncated = False
        acquired = False
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with locked_transport(self._lock, self._drop_transport_locked):
                    acquired = True
                    await self._connect_locked()
                    for attribute_id, name, label, native_type in _IDENTITY_BROWSE_ATTRIBUTES:
                        if wanted and not (
                            name.casefold().startswith(wanted) or label.casefold().startswith(wanted)
                        ):
                            continue
                        if len(matches) >= limit:
                            truncated = True
                            break
                        status, payload = await self._cip_request_locked(self._identity_request(attribute_id))
                        if status != 0:
                            raise ConnectorError(
                                "EIP_BROWSE",
                                f"Generic CIP identity attribute {attribute_id} browse failed with status 0x{status:02X}.",
                            )
                        try:
                            value = self._decode_attribute_value(
                                {
                                    "address_mode": "cip_object",
                                    "class_id": _IDENTITY_CLASS,
                                    "instance_id": _IDENTITY_INSTANCE,
                                    "attribute_id": attribute_id,
                                    "native_type": native_type,
                                },
                                payload,
                            )
                        except _DecodeReject as exc:
                            raise ConnectorError(
                                "EIP_BROWSE",
                                f"Generic CIP identity attribute {attribute_id} could not be decoded: {exc}.",
                            ) from None
                        matches.append({
                            "name": name,
                            "label": label,
                            "class_id": _IDENTITY_CLASS,
                            "instance_id": _IDENTITY_INSTANCE,
                            "attribute_id": attribute_id,
                            "native_type": native_type,
                            "value": value,
                            "address": {
                                "address_mode": "cip_object",
                                "class_id": _IDENTITY_CLASS,
                                "instance_id": _IDENTITY_INSTANCE,
                                "attribute_id": attribute_id,
                                "native_type": native_type,
                            },
                        })
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "Generic CIP identity browse timed out.") from None
        except ConnectorError as exc:
            self._last_error = exc.code
            raise
        self._last_error = None
        return BrowseResult(tuple(matches), truncated=truncated)

    async def browse(self, prefix: str | None = None, limit: int = 100) -> BrowseResult:
        limit = min(500, max(1, int(limit)))
        wanted = str(prefix).casefold() if prefix not in (None, "") else ""
        if self.config.target_profile == "generic_cip":
            return await self._browse_generic(wanted, limit)
        matches: list[dict[str, Any]] = []
        truncated = False
        scanned = 0
        start_instance = 0
        pages = 0
        acquired = False
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000.0):
                async with locked_transport(self._lock, self._drop_transport_locked):
                    acquired = True
                    await self._connect_locked()
                    while True:
                        if pages >= _MAX_BROWSE_PAGES or scanned >= _MAX_BROWSE_SCAN:
                            truncated = True
                            break
                        pages += 1
                        request = self._build_browse_request(start_instance)
                        status, data = await self._cip_request_locked(request)
                        if status not in (0, _CIP_STATUS_INSUFFICIENT_PACKETS):
                            raise ConnectorError("EIP_BROWSE", f"Logix symbol browse failed with status 0x{status:02X}.")
                        entries = self._parse_browse_entries(data)
                        last_instance = start_instance - 1
                        for instance, name, symbol_type in entries:
                            scanned += 1
                            last_instance = instance
                            if wanted and not name.casefold().startswith(wanted):
                                continue
                            if len(matches) >= limit:
                                truncated = True
                                continue
                            code = symbol_type & 0x0FFF
                            matches.append({
                                "tag_path": name,
                                "native_type": _SYMBOL_NATIVE_TYPES.get(code),
                            })
                        if status == 0:
                            break
                        if len(matches) >= limit:
                            truncated = True
                            break
                        if last_instance < start_instance:
                            break
                        start_instance = last_instance + 1
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "EtherNet/IP symbol browse timed out.") from None
        except ConnectorError as exc:
            self._last_error = exc.code
            raise
        self._last_error = None
        return BrowseResult(tuple(matches), truncated=truncated)
