"""Read-only BACnet/IP unicast driver.

Only confirmed ReadProperty and ReadPropertyMultiple over unicast BACnet/IP
are used. Broadcast discovery (Who-Is), WriteProperty, COV, BBMD/foreign
device registration and BACnet/SC are deliberately not implemented.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import socket
import time
from dataclasses import dataclass
from typing import Any

from bacpypes3.apdu import (
    AbortPDU,
    ErrorPDU,
    ErrorRejectAbortNack,
    ReadPropertyMultipleRequest,
    ReadPropertyRequest,
    RejectPDU,
)
from bacpypes3.basetypes import Error as BacnetError
from bacpypes3.basetypes import PropertyReference, ReadAccessSpecification
from bacpypes3.constructeddata import SequenceOf
from bacpypes3.ipv4.app import NormalApplication
from bacpypes3.local.device import DeviceObject
from bacpypes3.pdu import Address, IPv4Address, RemoteStation
from bacpypes3.primitivedata import (
    BitString,
    Boolean,
    CharacterString,
    Double,
    Enumerated,
    Integer,
    Null,
    ObjectIdentifier,
    ObjectType,
    PropertyIdentifier,
    Real,
    Unsigned,
)
from bacpypes3.settings import settings as bacnet_settings

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import BacnetIpConfig
from factorix_acquisition.aio import locked_transport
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

__all__ = ["BacnetIpDriver"]

_WAIT_TIMEOUT = "Timed out waiting for the shared BACnet/IP connection. No request was sent."

logger = logging.getLogger(__name__)

_MAX_RPM_FIELDS = 32
_MAX_BROWSE_LIMIT = 500
_MAX_BROWSE_SCAN = 1024
_TIMEOUT_ABORT_CODES = {
    8,   # applicationExceededReplyTime
    10,  # tsmTimeout
    64,  # serverTimeout
    65,  # noResponse
}
_INT_RANGES = {
    "int8": (-0x80, 0x7F),
    "uint8": (0, 0xFF),
    "int16": (-0x8000, 0x7FFF),
    "uint16": (0, 0xFFFF),
    "int32": (-0x80000000, 0x7FFFFFFF),
    "uint32": (0, 0xFFFFFFFF),
    "int64": (-0x8000000000000000, 0x7FFFFFFFFFFFFFFF),
    "uint64": (0, 0xFFFFFFFFFFFFFFFF),
}
_NATIVE_TYPES = frozenset({"bool", "string", "float32", "float64", *_INT_RANGES})
_PRESENT_VALUE_NATIVE = {
    "analog-input": "float32",
    "analog-output": "float32",
    "analog-value": "float32",
    "large-analog-value": "float64",
    "binary-input": "bool",
    "binary-output": "bool",
    "binary-value": "bool",
    "multi-state-input": "uint16",
    "multi-state-output": "uint16",
    "multi-state-value": "uint16",
    "integer-value": "int32",
    "positive-integer-value": "uint32",
    "accumulator": "uint32",
    "pulse-converter": "uint32",
    "characterstring-value": "string",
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
class _FieldPlan:
    index: int
    field_id: str
    address: dict[str, Any]
    objid: ObjectIdentifier
    prop: PropertyIdentifier
    property_name: str
    array_index: int | None
    native_type: str | None
    native_hint: str


def _field_id(field: dict[str, Any]) -> str:
    raw = field.get("id")
    if raw not in (None, ""):
        return str(raw)
    return str(field_key(field))


def _bounded_timeout(raw: Any, fallback: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(fallback)
    if value <= 0:
        value = int(fallback)
    return max(200, min(value, 30000))


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def _is_error_value(value: Any) -> bool:
    return isinstance(value, BacnetError) or (
        hasattr(value, "errorClass") and hasattr(value, "errorCode") and not isinstance(value, (int, str, float, bool))
    )


class BacnetIpDriver:
    """One persistent read-only BACnet/IP unicast session."""

    protocol_key = "bacnet_ip"
    can_write = False

    def __init__(
        self,
        config: dict[str, Any],
        allowlist: list[AllowedEndpoint],
        credential: str | None = None,
    ) -> None:
        del credential  # BACnet/IP as configured here has no credentials.
        try:
            self.config = BacnetIpConfig.model_validate(config)
        except (ValueError, TypeError):
            raise ConnectorError(
                "CONFIG",
                "Invalid BACnet/IP configuration; use a UDP endpoint, local device instance "
                "and matching DNET/DADR when routed.",
            ) from None
        cfg = self.config
        if cfg.local_bind_ip is not None:
            bind_ip = ipaddress.IPv4Address(cfg.local_bind_ip)
            if bind_ip.is_multicast or bind_ip == ipaddress.IPv4Address("255.255.255.255"):
                raise ConnectorError("CONFIG", "The local BACnet/IP bind address must be a unicast IPv4 interface.")
        self._dadr_bytes = bytes.fromhex(cfg.dadr) if cfg.dadr else None
        self._allowlist = allowlist
        self._lock = asyncio.Lock()
        self._app: NormalApplication | None = None
        self._pinned_host: str | None = None
        self._destination: Address | None = None
        self._last_error: str | None = None
        # Explicit route addressing (RemoteStation/DNET/DADR) is supported by the
        # bacpypes3 route-aware address mode. No discovery is ever started.
        bacnet_settings.route_aware = True

    # ------------------------------------------------------------------ session

    def _app_open(self) -> bool:
        app = self._app
        if app is None:
            return False
        server = getattr(getattr(app, "normal", None), "server", None)
        transport = getattr(server, "local_transport", None)
        if transport is None:
            return False
        try:
            return not transport.is_closing()
        except Exception:  # noqa: BLE001 - a broken transport is not connected
            return False

    @staticmethod
    def _close_app_object(app: Any) -> None:
        if app is None:
            return
        try:
            server = getattr(getattr(app, "normal", None), "server", None)
            if server is not None:
                for task in list(getattr(server, "_transport_tasks", ()) or ()):
                    if not task.done():
                        task.cancel()
        except Exception:  # noqa: BLE001 - cleanup must not mask the real error
            pass
        try:
            app.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask the real error
            pass

    def _close_app_locked(self) -> None:
        app, self._app = self._app, None
        self._close_app_object(app)

    async def _prepare_target_locked(self) -> None:
        cfg = self.config
        try:
            addresses = await asyncio.to_thread(
                assert_allowed,
                cfg.host,
                cfg.port,
                self._allowlist,
                scheme="bacnet",
                transport="udp",
            )
        except NetworkPolicyError as exc:
            self._last_error = exc.code
            raise ConnectorError(exc.code, str(exc)) from None
        pinned = next((item for item in addresses if ":" not in item), "")
        if not pinned:
            self._last_error = "UNSUPPORTED"
            raise ConnectorError("UNSUPPORTED", "BACnet/IP requires an approved IPv4 endpoint.")
        try:
            ipaddress.IPv4Address(pinned)
        except ValueError:
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", "The approved BACnet/IP endpoint did not resolve to IPv4.") from None
        router = IPv4Address((pinned, cfg.port))
        if cfg.dnet and self._dadr_bytes:
            destination: Address = RemoteStation(cfg.dnet, self._dadr_bytes, route=router)
        else:
            destination = router
        self._pinned_host = pinned
        self._destination = destination

    def _configure_timeout_locked(self, budget_ms: int) -> None:
        cfg = self.config
        retries = max(0, min(int(cfg.retries), 5))
        attempts = retries + 1
        per_attempt = max(10, int(budget_ms) // attempts)
        app = self._app
        device = getattr(app, "device_object", None) if app is not None else None
        if device is not None:
            device.apduTimeout = per_attempt
            device.numberOfApduRetries = retries

    async def _ensure_app_locked(self, budget_ms: int) -> None:
        if self._app_open():
            return
        self._close_app_locked()
        await self._prepare_target_locked()
        cfg = self.config
        bind_ip = cfg.local_bind_ip or "0.0.0.0"
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.bind((bind_ip, 0))
        except OSError:
            self._last_error = "NETWORK"
            raise ConnectorError("NETWORK", f"Cannot bind local BACnet/IP interface {bind_ip}:0.") from None
        finally:
            probe.close()
        device = DeviceObject(
            objectIdentifier=("device", cfg.local_device_instance),
            objectName=f"FactoriX-{cfg.local_device_instance}",
        )
        device.maxApduLengthAccepted = cfg.max_apdu
        retries = max(0, min(int(cfg.retries), 5))
        device.apduTimeout = max(10, int(budget_ms) // (retries + 1))
        device.numberOfApduRetries = retries
        try:
            # Binding an ephemeral port (port 0) is the documented bacpypes3 way to
            # disable its broadcast listener while still receiving unicast replies.
            app = NormalApplication(device, IPv4Address(f"{bind_ip}:0"))
        except (ValueError, TypeError):
            self._last_error = "CONFIG"
            raise ConnectorError("CONFIG", "Cannot create the local BACnet/IP client identity.") from None
        try:
            server = app.normal.server
            loop = asyncio.get_running_loop()
            wait_until = loop.time() + min(0.5, max(0.05, budget_ms / 1000.0 / 2.0))
            while getattr(server, "local_transport", None) is None:
                if loop.time() >= wait_until:
                    self._last_error = "NETWORK"
                    raise ConnectorError("NETWORK", f"Local BACnet/IP socket did not bind on {bind_ip}:0.")
                await asyncio.sleep(0.005)
            if server.local_transport.is_closing():
                self._last_error = "NETWORK"
                raise ConnectorError("NETWORK", f"Local BACnet/IP socket on {bind_ip}:0 closed during setup.")
        except BaseException:
            # Until bind succeeds the instance is local, not yet owned by self._app.
            self._close_app_object(app)
            raise
        self._app = app
        self._configure_timeout_locked(budget_ms)

    async def connect(self) -> None:
        budget_ms = _bounded_timeout(self.config.timeout_ms, 3000)
        budget_s = budget_ms / 1000.0
        acquired = False
        try:
            async with asyncio.timeout(budget_s + 0.25):
                async with locked_transport(self._lock, self._close_app_locked):
                    acquired = True
                    await self._ensure_app_locked(budget_ms)
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "BACnet/IP session setup exceeded its deadline.") from None
        except ConnectorError as exc:
            self._last_error = exc.code
            raise
        self._last_error = None

    async def close(self) -> None:
        async with self._lock:
            self._close_app_locked()
            self._last_error = None

    async def health(self) -> DriverHealth:
        connected = self._app_open()
        return DriverHealth(connected=connected, error_code=None if connected else self._last_error)

    # ------------------------------------------------------------------ RPC

    @staticmethod
    def _exception_info(exc: ErrorRejectAbortNack) -> tuple[str, str]:
        if isinstance(exc, AbortPDU):
            reason = exc.apduAbortRejectReason
            if int(reason) in _TIMEOUT_ABORT_CODES:
                return "TIMEOUT", f"BACnet request timed out ({reason})."
            return "BACNET_ABORT", f"BACnet request aborted ({reason})."
        if isinstance(exc, RejectPDU):
            return "BACNET_REJECT", f"BACnet request rejected ({exc.apduAbortRejectReason})."
        if isinstance(exc, ErrorPDU):
            error_class = getattr(exc, "errorClass", None)
            error_code = getattr(exc, "errorCode", None)
            if error_class is not None or error_code is not None:
                return "BACNET_ERROR", f"BACnet error {error_class}: {error_code}."
            return "BACNET_ERROR", "BACnet returned an error response."
        return "PROTOCOL", "BACnet request failed."

    async def _read_property_locked(
        self,
        objid: ObjectIdentifier,
        prop: PropertyIdentifier,
        array_index: int | None,
        deadline: float,
    ) -> Any:
        app = self._app
        address = self._destination
        if app is None or address is None:
            raise ConnectorError("NETWORK", "BACnet/IP session is not connected.")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ConnectorError("TIMEOUT", "BACnet/IP request exceeded its deadline.")
        try:
            async with asyncio.timeout(remaining + 0.05):
                value = await app.read_property(address, objid, prop, array_index=array_index)
        except TimeoutError:
            self._last_error = "TIMEOUT"
            self._close_app_locked()
            raise ConnectorError("TIMEOUT", "BACnet/IP request exceeded its deadline.") from None
        except ErrorRejectAbortNack as exc:
            code, detail = self._exception_info(exc)
            if code == "TIMEOUT":
                self._last_error = code
                self._close_app_locked()
            raise ConnectorError(code, detail) from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - library decode cast errors
            logger.debug("BACnet/IP ReadProperty failed: %r", exc)
            raise ConnectorError("DECODE", "The BACnet property value could not be decoded.") from None
        if isinstance(value, ErrorRejectAbortNack):
            code, detail = self._exception_info(value)
            if code == "TIMEOUT":
                self._last_error = code
                self._close_app_locked()
            raise ConnectorError(code, detail)
        if isinstance(value, str) and value in {"-no object class-", "-no property type-"}:
            raise ConnectorError("UNSUPPORTED", "The local BACnet vocabulary does not describe this property.")
        return value

    async def _read_property_multiple_locked(
        self,
        address: Address,
        parameter_list: list[tuple[ObjectIdentifier, list[PropertyReference]]],
        deadline: float,
    ) -> list[tuple[Any, Any, Any, Any]]:
        app = self._app
        if app is None:
            raise ConnectorError("NETWORK", "BACnet/IP session is not connected.")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ConnectorError("TIMEOUT", "BACnet/IP request exceeded its deadline.")
        try:
            async with asyncio.timeout(remaining + 0.05):
                result = await app.read_property_multiple(address, parameter_list)
        except TimeoutError:
            self._last_error = "TIMEOUT"
            self._close_app_locked()
            raise ConnectorError("TIMEOUT", "BACnet/IP request exceeded its deadline.") from None
        except ErrorRejectAbortNack as exc:
            code, detail = self._exception_info(exc)
            if code == "TIMEOUT":
                self._last_error = code
                self._close_app_locked()
            raise ConnectorError(code, detail) from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - library decode cast errors
            logger.debug("BACnet/IP ReadPropertyMultiple failed: %r", exc)
            raise ConnectorError("DECODE", "The BACnet property value could not be decoded.") from None
        if isinstance(result, ErrorRejectAbortNack):
            code, detail = self._exception_info(result)
            if code == "TIMEOUT":
                self._last_error = code
                self._close_app_locked()
            raise ConnectorError(code, detail)
        if not isinstance(result, list):
            raise ConnectorError("PROTOCOL", "BACnet ReadPropertyMultiple returned an invalid response.")
        return result

    # ------------------------------------------------------------------ decode

    @staticmethod
    def _to_int(value: Any) -> int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, Boolean):
            return int(value)
        if isinstance(value, BitString):
            return sum((1 << index) for index, bit in enumerate(value) if bit)
        if isinstance(value, Enumerated):
            return int(value)
        if isinstance(value, ObjectIdentifier):
            return int(value)
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        raise _DecodeReject("DECODE", "The BACnet value is not an integer.")

    @staticmethod
    def _to_float(value: Any) -> float:
        if isinstance(value, (bool, Boolean)):
            raise _DecodeReject("DECODE", "The BACnet Boolean value is not numeric.")
        if isinstance(value, Enumerated):
            return float(int(value))
        if isinstance(value, (int, float)):
            number = float(value)
            if not math.isfinite(number):
                raise _DecodeReject("DECODE", "The BACnet numeric value is not finite.")
            return number
        raise _DecodeReject("DECODE", "The BACnet value is not numeric.")

    @staticmethod
    def _to_string(value: Any) -> str:
        if isinstance(value, str):
            return str(value)
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).decode("utf-8", "replace")
        if isinstance(value, ObjectIdentifier):
            return str(value)
        if isinstance(value, BitString):
            return str(value)
        if isinstance(value, (list, tuple)):
            return json.dumps(
                [str(item) if isinstance(item, ObjectIdentifier) else item for item in value],
                separators=(",", ":"),
                default=str,
            )
        return str(value)

    @classmethod
    def _decode_value(
        cls,
        value: Any,
        *,
        native_type: str | None,
        property_name: str | None = None,
    ) -> tuple[Any, str]:
        if value is None or isinstance(value, Null):
            return None, native_type or "unknown"
        if native_type is not None:
            native = str(native_type).lower()
            if native not in _NATIVE_TYPES:
                raise _DecodeReject("UNSUPPORTED", f"Unsupported BACnet native type '{native_type}'.")
            if native == "bool":
                if isinstance(value, (bool, Boolean)):
                    return bool(int(value)), native
                if isinstance(value, BitString):
                    return any(bool(bit) for bit in value), native
                if isinstance(value, int) and int(value) in (0, 1):
                    return bool(value), native
                raise _DecodeReject("DECODE", "The BACnet value cannot be decoded as bool.")
            if native in _INT_RANGES:
                number = cls._to_int(value)
                low, high = _INT_RANGES[native]
                if not low <= number <= high:
                    raise _DecodeReject("DECODE", f"The BACnet value is outside the {native} range.")
                return number, native
            if native in {"float32", "float64"}:
                return cls._to_float(value), native
            return cls._to_string(value), native

        # Infer a canonical type from the decoded BACnet value.
        if isinstance(value, (bool, Boolean)):
            return bool(int(value)), "bool"
        if isinstance(value, Double):
            return float(value), "float64"
        if isinstance(value, Real):
            return float(value), "float32"
        if isinstance(value, BitString):
            return str(value), "string"
        if isinstance(value, Enumerated):
            if property_name in {"units", "reliability"}:
                return str(value), "string"
            return int(value), "uint32"
        if isinstance(value, Unsigned):
            return int(value), "uint32"
        if isinstance(value, Integer):
            return int(value), "int32"
        if isinstance(value, int):
            return int(value), "int64" if value < 0 else "uint32"
        if isinstance(value, float):
            if not math.isfinite(value):
                raise _DecodeReject("DECODE", "The BACnet numeric value is not finite.")
            return value, "float64"
        if isinstance(value, ObjectIdentifier):
            return str(value), "string"
        if isinstance(value, CharacterString) or isinstance(value, str):
            return str(value), "string"
        if isinstance(value, (list, tuple)):
            return cls._to_string(value), "string"
        raise _DecodeReject("UNSUPPORTED", "Unsupported BACnet property value type.")

    # ------------------------------------------------------------------ fields

    @staticmethod
    def _prop_reference(plan: _FieldPlan) -> PropertyReference:
        reference = PropertyReference(propertyIdentifier=plan.prop)
        if plan.array_index is not None:
            reference.propertyArrayIndex = plan.array_index
        return reference

    def _rpm_request_size(self, plans: list[_FieldPlan]) -> int:
        specifications = [
            ReadAccessSpecification(
                objectIdentifier=plan.objid,
                listOfPropertyReferences=[self._prop_reference(plan)],
            )
            for plan in plans
        ]
        request = ReadPropertyMultipleRequest(
            listOfReadAccessSpecifications=SequenceOf(ReadAccessSpecification)(specifications)
        )
        # APCI.encode adds a 4-byte confirmed-request header around pduData.
        return len(request.encode().pduData) + 4

    def _plan_chunks(self, plans: list[_FieldPlan]) -> list[list[_FieldPlan]]:
        chunks: list[list[_FieldPlan]] = []
        current: list[_FieldPlan] = []
        limit = self.config.max_apdu
        for plan in plans:
            trial = [*current, plan]
            if current and (len(trial) > _MAX_RPM_FIELDS or self._rpm_request_size(trial) > limit):
                chunks.append(current)
                current = [plan]
            else:
                current = trial
        if current:
            chunks.append(current)
        return chunks

    @staticmethod
    def _plan_field(index: int, field_id: str, address: dict[str, Any], native_hint: str) -> _FieldPlan:
        try:
            obj_type = ObjectType(str(address["object_type"]))
            objid = ObjectIdentifier((obj_type, int(address["object_instance"])))
            prop = PropertyIdentifier(str(address["property"]))
            array_index = address.get("array_index")
            if array_index is not None:
                array_index = int(array_index)
            native = address.get("native_type")
            native_type = str(native).lower() if native not in (None, "") else None
        except (KeyError, TypeError, ValueError):
            raise _FieldReject("ADDRESS", "Invalid BACnet object, property or array address.") from None
        return _FieldPlan(
            index=index,
            field_id=field_id,
            address=dict(address),
            objid=objid,
            prop=prop,
            property_name=str(address["property"]),
            array_index=array_index,
            native_type=native_type,
            native_hint=native_type or native_hint or "unknown",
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

    def _store_value(self, plan: _FieldPlan, value: Any, results: list[ReadResult | None]) -> None:
        try:
            decoded, native = self._decode_value(
                value,
                native_type=plan.native_type,
                property_name=plan.property_name,
            )
        except _DecodeReject as exc:
            results[plan.index] = self._bad_result(plan.field_id, plan.native_hint, exc.code)
            return
        results[plan.index] = ReadResult(
            field_id=plan.field_id,
            value=decoded,
            native_type=native,
            acquired_at=now_iso(),
            source_time=None,
            quality="GOOD",
            error_code=None,
        )

    async def _read_single_into_locked(
        self,
        plan: _FieldPlan,
        results: list[ReadResult | None],
        deadline: float,
    ) -> None:
        try:
            value = await self._read_property_locked(plan.objid, plan.prop, plan.array_index, deadline)
        except ConnectorError as exc:
            if exc.code in {"BACNET_ERROR", "BACNET_REJECT", "BACNET_ABORT", "DECODE", "UNSUPPORTED"}:
                results[plan.index] = self._bad_result(plan.field_id, plan.native_hint, exc.code)
                return
            raise
        self._store_value(plan, value, results)

    async def _fallback_individual_locked(
        self,
        chunk: list[_FieldPlan],
        results: list[ReadResult | None],
        deadline: float,
    ) -> None:
        for plan in chunk:
            await self._read_single_into_locked(plan, results, deadline)

    async def _read_rpm_chunk_locked(
        self,
        chunk: list[_FieldPlan],
        results: list[ReadResult | None],
        deadline: float,
    ) -> None:
        address = self._destination
        if address is None:
            raise ConnectorError("NETWORK", "BACnet/IP session is not connected.")
        parameters = [(plan.objid, [self._prop_reference(plan)]) for plan in chunk]
        try:
            items = await self._read_property_multiple_locked(address, parameters, deadline)
        except ConnectorError as exc:
            if exc.code in {
                "BACNET_ERROR",
                "BACNET_REJECT",
                "BACNET_ABORT",
                "DECODE",
                "PROTOCOL",
                "UNSUPPORTED",
            }:
                await self._fallback_individual_locked(chunk, results, deadline)
                return
            raise
        if len(items) != len(chunk):
            await self._fallback_individual_locked(chunk, results, deadline)
            return
        for plan, item in zip(chunk, items):
            if not isinstance(item, (tuple, list)) or len(item) != 4:
                await self._fallback_individual_locked(chunk, results, deadline)
                return
            objid, prop, array_index, value = item
            try:
                matches = (
                    tuple(objid) == tuple(plan.objid)
                    and int(prop) == int(plan.prop)
                    and (array_index if array_index is None else int(array_index)) == plan.array_index
                )
            except (TypeError, ValueError):
                matches = False
            if not matches:
                await self._fallback_individual_locked(chunk, results, deadline)
                return
            if _is_error_value(value):
                results[plan.index] = self._bad_result(plan.field_id, plan.native_hint, "BACNET_ERROR")
                continue
            if value is None:
                results[plan.index] = self._bad_result(plan.field_id, plan.native_hint, "PROTOCOL")
                continue
            self._store_value(plan, value, results)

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
        plans: list[_FieldPlan] = []
        for index, field in enumerate(fields):
            field_id = _field_id(field)
            raw_address = field_address(field)
            checked = validate_address_patch(
                "bacnet_ip",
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
                plan = self._plan_field(index, field_id, checked.address, native_hint)
            except _FieldReject:
                results[index] = self._bad_result(field_id, native_hint, "ADDRESS")
                continue
            plans.append(plan)

        if plans:
            budget_ms = _bounded_timeout(timeout_ms, self.config.timeout_ms)
            budget_s = budget_ms / 1000.0
            deadline = asyncio.get_running_loop().time() + budget_s
            acquired = False
            try:
                async with asyncio.timeout(budget_s + 0.25):
                    async with locked_transport(self._lock, self._close_app_locked):
                        acquired = True
                        try:
                            await self._ensure_app_locked(budget_ms)
                            self._configure_timeout_locked(budget_ms)
                            for chunk in self._plan_chunks(plans):
                                if len(chunk) == 1:
                                    await self._read_single_into_locked(chunk[0], results, deadline)
                                else:
                                    await self._read_rpm_chunk_locked(chunk, results, deadline)
                        except ConnectorError as exc:
                            if exc.code == "TIMEOUT":
                                self._last_error = "TIMEOUT"
                                self._close_app_locked()
                            else:
                                self._last_error = exc.code
                            raise
                        else:
                            self._last_error = None
            except TimeoutError:
                if not acquired:
                    raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
                self._last_error = "TIMEOUT"
                raise ConnectorError("TIMEOUT", "BACnet/IP read exceeded its deadline.") from None

        final: list[ReadResult] = []
        for index, row in enumerate(results):
            if row is None:
                field = fields[index]
                field_id = _field_id(field)
                raw_address = field_address(field)
                native_hint = str(raw_address.get("native_type") or field.get("native_datatype") or "unknown")
                row = self._bad_result(field_id, native_hint, "PROTOCOL")
            final.append(row)
        return final

    # ------------------------------------------------------------------ browse

    @staticmethod
    def _browse_item(oid: Any) -> dict[str, Any] | None:
        if isinstance(oid, ObjectIdentifier):
            obj_type_value, instance_value = oid[0], oid[1]
        elif isinstance(oid, (tuple, list)) and len(oid) == 2:
            obj_type_value, instance_value = oid
        else:
            return None
        try:
            obj_type = obj_type_value if isinstance(obj_type_value, ObjectType) else ObjectType(obj_type_value)
            instance = int(instance_value)
            obj_type_name = str(obj_type)
        except (TypeError, ValueError):
            return None
        if not 0 <= instance <= 4194302:
            return None
        default_property = "object-name" if obj_type_name == "device" else "present-value"
        native_type = _PRESENT_VALUE_NATIVE.get(obj_type_name)
        item: dict[str, Any] = {
            "object_type": obj_type_name,
            "object_instance": instance,
            "property": default_property,
            "object_identifier": f"{obj_type_name},{instance}",
            "label": f"{obj_type_name},{instance}",
        }
        if native_type:
            item["native_type"] = native_type
        item["address"] = {
            "object_type": obj_type_name,
            "object_instance": instance,
            "property": default_property,
            **({"native_type": native_type} if native_type else {}),
        }
        return item

    async def _read_object_list_locked(
        self,
        device_objid: ObjectIdentifier,
        deadline: float,
    ) -> tuple[list[Any], bool]:
        try:
            value = await self._read_property_locked(device_objid, PropertyIdentifier.objectList, None, deadline)
            if isinstance(value, (list, tuple)) and not isinstance(value, (str, bytes, bytearray)):
                objects = list(value)
                return objects[:_MAX_BROWSE_SCAN], len(objects) > _MAX_BROWSE_SCAN
            raise ConnectorError("PROTOCOL", "The BACnet object-list property was not an array.")
        except ConnectorError as exc:
            if exc.code not in {"BACNET_ABORT", "BACNET_ERROR", "BACNET_REJECT"}:
                raise
            self._last_error = None
            fallback_error = exc
        try:
            length_value = await self._read_property_locked(
                device_objid, PropertyIdentifier.objectList, 0, deadline
            )
            count = self._to_int(length_value)
            if count < 0:
                raise _DecodeReject("PROTOCOL", "The BACnet object-list length is invalid.")
        except _DecodeReject:
            raise fallback_error from None
        except ConnectorError as exc:
            if exc.code in {"BACNET_ERROR", "BACNET_REJECT", "BACNET_ABORT"}:
                raise fallback_error from None
            raise
        scan = min(count, _MAX_BROWSE_SCAN)
        objects: list[Any] = []
        for index in range(1, scan + 1):
            try:
                objects.append(
                    await self._read_property_locked(
                        device_objid, PropertyIdentifier.objectList, index, deadline
                    )
                )
            except ConnectorError as exc:
                if exc.code in {"BACNET_ERROR", "BACNET_REJECT", "BACNET_ABORT", "DECODE", "UNSUPPORTED"}:
                    break
                raise
        return objects, count > scan

    async def browse(self, prefix: str | None = None, limit: int = 100) -> BrowseResult:
        limit = min(_MAX_BROWSE_LIMIT, max(1, int(limit)))
        wanted = str(prefix).casefold() if prefix not in (None, "") else ""
        budget_ms = _bounded_timeout(self.config.timeout_ms, 3000)
        budget_s = budget_ms / 1000.0
        deadline = asyncio.get_running_loop().time() + budget_s
        acquired = False
        try:
            async with asyncio.timeout(budget_s + 0.25):
                async with locked_transport(self._lock, self._close_app_locked):
                    acquired = True
                    try:
                        await self._ensure_app_locked(budget_ms)
                        self._configure_timeout_locked(budget_ms)
                        target_instance = (
                            self.config.target_device_instance
                            if self.config.target_device_instance is not None
                            else 4194303
                        )
                        device_objid = ObjectIdentifier((ObjectType.device, int(target_instance)))
                        objects, scan_truncated = await self._read_object_list_locked(device_objid, deadline)
                        matches: list[dict[str, Any]] = []
                        truncated = scan_truncated
                        for oid in objects:
                            item = self._browse_item(oid)
                            if item is None:
                                continue
                            label = item["label"].casefold()
                            obj_type_name = item["object_type"].casefold()
                            if wanted and not (label.startswith(wanted) or obj_type_name.startswith(wanted)):
                                continue
                            if len(matches) >= limit:
                                truncated = True
                                break
                            matches.append(item)
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        if exc.code in {"TIMEOUT", "NETWORK"}:
                            self._close_app_locked()
                        raise
                    else:
                        self._last_error = None
                        return BrowseResult(tuple(matches), truncated=truncated)
        except TimeoutError:
            if not acquired:
                raise ConnectorError("TIMEOUT", _WAIT_TIMEOUT) from None
            self._last_error = "TIMEOUT"
            raise ConnectorError("TIMEOUT", "BACnet/IP browse exceeded its deadline.") from None

    # ------------------------------------------------------------------ commissioning

    async def test_connection(self) -> TestConnectionResult:
        budget_ms = _bounded_timeout(self.config.timeout_ms, 3000)
        budget_s = budget_ms / 1000.0
        started = time.monotonic()
        acquired = False
        try:
            async with asyncio.timeout(budget_s + 0.25):
                async with locked_transport(self._lock, self._close_app_locked):
                    acquired = True
                    try:
                        await self._ensure_app_locked(budget_ms)
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        return TestConnectionResult(
                            stages=(
                                TestStageResult("REACH", "FAILED", _elapsed_ms(started), str(exc)),
                                TestStageResult("AUTH", "NOT_APPLICABLE", 0.0, "BACnet/IP has no authentication."),
                            ),
                            samples=(),
                            error_code=exc.code,
                        )
                    reach = TestStageResult(
                        "REACH",
                        "PASSED",
                        _elapsed_ms(started),
                        f"UDP endpoint {self._pinned_host}:{self.config.port} allowed; local ephemeral socket bound.",
                    )
                    self._configure_timeout_locked(budget_ms)
                    deadline = asyncio.get_running_loop().time() + budget_s
                    target_instance = self.config.target_device_instance
                    request_instance = 4194303 if target_instance is None else int(target_instance)
                    device_objid = ObjectIdentifier((ObjectType.device, request_instance))
                    try:
                        value = await self._read_property_locked(
                            device_objid,
                            PropertyIdentifier.objectIdentifier,
                            None,
                            deadline,
                        )
                        if not isinstance(value, ObjectIdentifier):
                            if isinstance(value, (tuple, list)) and len(value) == 2:
                                value = ObjectIdentifier((ObjectType(value[0]), int(value[1])))
                            else:
                                raise ConnectorError("PROTOCOL", "BACnet device identity was not an object identifier.")
                        if target_instance is not None and (
                            int(value[0]) != int(ObjectType.device) or int(value[1]) != int(target_instance)
                        ):
                            raise ConnectorError(
                                "BACNET_IDENTITY",
                                f"BACnet device identity {value} does not match configured target instance "
                                f"{target_instance}.",
                            )
                        mapped, _native = self._decode_value(
                            value, native_type="string", property_name="object-identifier"
                        )
                        detail = f"BACnet/IP device responded with object identifier {mapped}."
                    except ConnectorError as exc:
                        self._last_error = exc.code
                        self._close_app_locked()
                        detail = str(exc)
                        if target_instance is None and exc.code == "BACNET_ERROR":
                            detail += " The device may not support the BACnet device wildcard 4194303."
                        return TestConnectionResult(
                            stages=(
                                reach,
                                TestStageResult("PROTOCOL", "FAILED", _elapsed_ms(started), detail),
                                TestStageResult("AUTH", "NOT_APPLICABLE", 0.0, "BACnet/IP has no authentication."),
                            ),
                            samples=(),
                            error_code=exc.code,
                        )
                    self._last_error = None
                    return TestConnectionResult(
                        stages=(
                            reach,
                            TestStageResult("PROTOCOL", "PASSED", _elapsed_ms(started), detail),
                            TestStageResult("AUTH", "NOT_APPLICABLE", 0.0, "BACnet/IP has no authentication."),
                        ),
                        samples=(),
                        error_code=None,
                    )
        except TimeoutError:
            if acquired:
                self._last_error = "TIMEOUT"
            detail = "BACnet/IP test timed out." if acquired else _WAIT_TIMEOUT
            return TestConnectionResult(
                stages=(
                    TestStageResult("REACH", "FAILED", _elapsed_ms(started), detail),
                    TestStageResult("AUTH", "NOT_APPLICABLE", 0.0, "BACnet/IP has no authentication."),
                ),
                samples=(),
                error_code="TIMEOUT",
            )
