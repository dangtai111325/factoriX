"""Static registry for Acquisition connector construction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from factorix.domain.network import AllowedEndpoint, assert_allowed
from factorix_acquisition.connectors.bacnet_ip import BacnetIpDriver
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
from factorix_acquisition.connectors.beckhoff_ads import BeckhoffAdsDriver
from factorix_acquisition.connectors.http_pull import HttpPullConnector
from factorix_acquisition.connectors.modbus import ModbusConnector
from factorix_acquisition.connectors.mitsubishi_mc import MitsubishiMcDriver
from factorix_acquisition.connectors.mqtt import MqttConnector
from factorix_acquisition.connectors.omron_fins import OmronFinsDriver
from factorix_acquisition.connectors.opcua import OpcUaConnector
from factorix_acquisition.connectors.siemens_s7 import SiemensS7Driver
from factorix_acquisition.connectors.sql_database import SqlDatabaseDriver
from factorix_acquisition.connectors.ws import WebSocketConnector
from factorix_acquisition.driver_contract import ProtocolDriver
from factorix_acquisition.jobs import http_headers

if TYPE_CHECKING:
    from factorix_acquisition.jobs import JobSpec
    from factorix_acquisition.runtime import AcquisitionRuntime


async def _make_modbus_tcp(self: AcquisitionRuntime, spec: JobSpec) -> Any:
    config = spec.config
    timeout_ms = int(config.get("timeout_ms") or 0)
    host = str(config["host"])
    port = int(config.get("port") or 502)
    assert_allowed(host, port, self.allowlist)
    return ModbusConnector(host, port, timeout_s=max(timeout_ms or 3000, 200) / 1000, retries=int(config.get("retries") or 0))


async def _make_opcua(self: AcquisitionRuntime, spec: JobSpec) -> Any:
    config = spec.config
    timeout_ms = int(config.get("timeout_ms") or 0)
    connection = spec.connection
    username = str(config.get("username") or "") or None
    password = None
    if username and not config.get("anonymous") and connection.get("secret_ref"):
        password = await self.secret(str(connection["secret_ref"]))
        self._baked_secrets[spec.connection_id] = (str(connection["secret_ref"]), password)
    return OpcUaConnector(
        str(config["endpoint"]),
        self.allowlist,
        timeout_s=max(timeout_ms or 4000, 200) / 1000,
        security_mode=config.get("security_mode"),
        security_policy=config.get("security_policy"),
        username=username,
        password=password,
    )


async def _make_mqtt(self: AcquisitionRuntime, spec: JobSpec) -> Any:
    config = spec.config
    timeout_ms = int(config.get("timeout_ms") or 0)
    connection = spec.connection
    password = None
    if not config.get("anonymous", True) and config.get("username") and connection.get("secret_ref"):
        password = await self.secret(str(connection["secret_ref"]))
        self._baked_secrets[spec.connection_id] = (str(connection["secret_ref"]), password)
    mqtt = MqttConnector(
        str(config["host"]),
        int(config.get("port") or 1883),
        self.allowlist,
        str(config.get("client_id") or f"fx-{spec.connection_id[:8]}"),
        username=str(config.get("username") or "") or None,
        password=password,
        keepalive=int(config.get("keepalive") or 60),
        # Persistent session by default (QoS 1 messages are queued by the broker while the
        # client reconnects). An explicit clean_session=true in the connection keeps the old way.
        clean_session=bool(config.get("clean_session", False)),
        tls=bool(config.get("tls", False)),
        ca_pem=config.get("ca_pem"),
        tls_insecure=not bool(config.get("tls_verify", True)),
        protocol_version=str(config.get("protocol_version") or "3.1.1"),
    )
    await mqtt.start()
    return mqtt


async def _make_http(self: AcquisitionRuntime, spec: JobSpec) -> Any:
    config = spec.config
    timeout_ms = int(config.get("timeout_ms") or 0)
    http_conn = HttpPullConnector(
        str(config.get("base_url") or config.get("url") or ""),
        self.allowlist,
        timeout_s=max(timeout_ms or 5000, 200) / 1000,
        query=config.get("query") or None,
        rate_limit_per_min=config.get("rate_limit_per_min"),
    )
    await http_conn.prewarm(ssl_always=False)
    return http_conn


async def _make_websocket(self: AcquisitionRuntime, spec: JobSpec) -> Any:
    config = spec.config
    timeout_ms = int(config.get("timeout_ms") or 0)
    connection = spec.connection
    headers = await http_headers(config, connection.get("secret_ref"), self.secret)
    if connection.get("secret_ref") and str(config.get("auth") or "none") != "none":
        ref = str(connection["secret_ref"])
        self._baked_secrets[spec.connection_id] = (ref, await self.secret(ref))
    ws = WebSocketConnector(str(config.get("url") or ""), self.allowlist, headers=headers, timeout_s=max(timeout_ms or 10000, 200) / 1000)
    await ws.start()
    return ws


@dataclass(frozen=True, slots=True)
class ReadOnlyFactory:
    construct: Callable[[dict[str, Any], list[AllowedEndpoint], str | None], ProtocolDriver]


DRIVERS = {
    "modbus_tcp": _make_modbus_tcp,
    "opcua": _make_opcua,
    "mqtt": _make_mqtt,
    "http": _make_http,
    "websocket": _make_websocket,
    "siemens_s7": ReadOnlyFactory(SiemensS7Driver),
    "mitsubishi_mc": ReadOnlyFactory(MitsubishiMcDriver),
    "omron_fins": ReadOnlyFactory(OmronFinsDriver),
    "beckhoff_ads": ReadOnlyFactory(BeckhoffAdsDriver),
    "ethernet_ip": ReadOnlyFactory(EthernetIpDriver),
    "bacnet_ip": ReadOnlyFactory(BacnetIpDriver),
    "sql_database": ReadOnlyFactory(SqlDatabaseDriver),
}


async def create_driver(runtime: AcquisitionRuntime, spec: JobSpec) -> Any:
    factory = DRIVERS.get(spec.protocol)
    if factory is None:
        raise ConnectorError("PROTOCOL", f"Protocol '{spec.protocol}' is not supported.")
    if isinstance(factory, ReadOnlyFactory):
        ref = spec.connection.get("secret_ref")
        credential = await runtime.secret(str(ref)) if ref else None
        allowed = runtime.allowlist_for(spec.protocol, spec.config)
        return factory.construct(spec.config, allowed, credential)
    return await factory(runtime, spec)


def read_only_factory(protocol: str) -> ReadOnlyFactory:
    factory = DRIVERS.get(protocol)
    if not isinstance(factory, ReadOnlyFactory):
        raise ConnectorError("PROTOCOL", "This read-only connector is not enabled.")
    return factory
