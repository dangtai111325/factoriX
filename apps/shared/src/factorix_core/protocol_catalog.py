"""Transport-independent acquisition protocol metadata shared by Center and Edge."""

from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Literal


@dataclass(frozen=True, slots=True)
class ProtocolCapabilities:
    can_test: bool = True
    can_poll: bool = True
    can_subscribe: bool = False
    can_batch_read: bool = False
    can_browse: bool = False
    can_discover: bool = False
    can_write: bool = False
    can_query_preview: bool = False


@dataclass(frozen=True, slots=True)
class ProtocolSpec:
    label: str
    category: str
    transport: Literal["tcp", "udp", "http", "ws"]
    default_port: int | None
    help_text: str
    capabilities: ProtocolCapabilities
    aliases: tuple[str, ...] = ()
    public_key: str | None = None
    default_job_mode: Literal["POLL", "SUBSCRIBE"] = "POLL"
    default_interval_ms: int | None = 1000
    min_interval_ms: int = 200
    port_policy: str = "standard"
    schema_version: int = 1


_C = ProtocolCapabilities
PROTOCOL_CATALOG = MappingProxyType({
    "modbus_tcp": ProtocolSpec("Modbus TCP", "industrial_plc", "tcp", 502, "Host, port, unit ID and register map.", _C(can_discover=True, can_batch_read=True), ("modbus",)),
    "opcua": ProtocolSpec("OPC UA", "automation_bms", "tcp", 4840, "Endpoint, security settings and node IDs.", _C(can_subscribe=True, can_discover=True, can_batch_read=True), ("opc_ua",), "opc_ua"),
    "mqtt": ProtocolSpec("MQTT", "messaging_iot", "tcp", 1883, "Broker, topics and authentication settings.", _C(can_poll=False, can_subscribe=True, can_discover=True), ("mqtt_client",), "mqtt_client", "SUBSCRIBE", None),
    "http": ProtocolSpec("HTTP / REST", "web_api", "http", 80, "Base URL, request path and authentication settings.", _C(can_discover=True), ("http_pull",), "http_pull", default_interval_ms=5000, min_interval_ms=1000),
    "websocket": ProtocolSpec("WebSocket", "messaging_iot", "ws", 80, "WebSocket URL and expected payload shape.", _C(can_poll=False, can_subscribe=True, can_discover=True), ("ws",), default_job_mode="SUBSCRIBE"),
    "siemens_s7": ProtocolSpec("Siemens S7", "industrial_plc", "tcp", 102, "Classic S7 endpoint, rack and slot, and an absolute address map.", _C(can_batch_read=True), ("s7",)),
    "mitsubishi_mc": ProtocolSpec("Mitsubishi MC / SLMP", "industrial_plc", "tcp", 5007, "Match the GX Works port, 3E/4E frame, Binary/ASCII encoding and TCP/unicast UDP.", _C(can_batch_read=True), ("mc", "slmp", "melsec"), port_policy="plc_configured"),
    "ethernet_ip": ProtocolSpec("EtherNet/IP (CIP)", "industrial_plc", "tcp", 44818, "Read Logix symbolic tags or Generic CIP object attributes over Explicit TCP.", _C(can_batch_read=True, can_browse=True), ("eip", "cip")),
    "omron_fins": ProtocolSpec("Omron FINS", "industrial_plc", "tcp", 9600, "FINS/TCP or unicast FINS/UDP, node settings and memory area map.", _C(can_batch_read=True), ("fins",)),
    "beckhoff_ads": ProtocolSpec("Beckhoff ADS / AMS", "industrial_plc", "tcp", 48898, "Verify the configured TwinCAT route, both AMS Net IDs, runtime ADS port and symbols.", _C(can_batch_read=True, can_browse=True), ("ads", "ams")),
    "bacnet_ip": ProtocolSpec("BACnet/IP", "automation_bms", "udp", 47808, "Unicast device endpoint, device instances and object/property IDs.", _C(can_batch_read=True, can_browse=True), ("bacnet",)),
    "sql_database": ProtocolSpec("SQL / Database", "database", "tcp", None, "Engine, endpoint, SELECT-only database account, trusted TLS CA and a Snapshot query.", _C(can_batch_read=True, can_browse=True, can_query_preview=True), ("sql", "database"), default_interval_ms=5000, port_policy="engine"),
})
STORED_PROTOCOLS = tuple(PROTOCOL_CATALOG)
PUBLIC_PROTOCOL_ALIASES = MappingProxyType({alias: key for key, spec in PROTOCOL_CATALOG.items() for alias in spec.aliases})


def normalize_protocol(raw: str) -> str:
    return PUBLIC_PROTOCOL_ALIASES.get(raw, raw)


def capabilities_by_protocol() -> dict[str, dict[str, bool]]:
    return {key: asdict(spec.capabilities) for key, spec in PROTOCOL_CATALOG.items()}
