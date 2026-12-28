"""OPC UA read-only client. Write services are not exposed.

One persistent session per connection. The asyncua watchdog probes the server every
``watchdog_s`` and gives each probe the same time to answer; on loss the session is marked
down and the next read reconnects (the job loop applies backoff). Subscriptions are owned by
the job that created them and are re-created after a reconnect (``generation`` changes).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable

from asyncua import Client, ua
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
from factorix_core import opcua_profile as opc
from asyncua.client.ua_client import UaClientState

from factorix.domain.modbus_decode import shortest_float32
from factorix.domain.network import AllowedEndpoint, assert_url
from factorix_acquisition.aio import bounded
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.timeutil import iso_ms, now_iso

logger = logging.getLogger(__name__)

WATCHDOG_MIN_S = 5.0
CONNECT_FACTOR = 3
MAX_READ_TIMEOUTS_BEFORE_RESET = 2

_AUTH_STATUS = {
    "BadUserAccessDenied",
    "BadIdentityTokenInvalid",
    "BadIdentityTokenRejected",
    "BadUserSignatureInvalid",
}
_SECURITY_STATUS = {
    "BadSecurityPolicyRejected",
    "BadSecurityChecksFailed",
    "BadCertificateInvalid",
    "BadCertificateUntrusted",
    "BadCertificateTimeInvalid",
    "BadCertificateUriInvalid",
    "BadCertificateHostNameInvalid",
    "BadCertificateUseNotAllowed",
    "BadCertificateRevoked",
    "BadSecurityModeRejected",
}


def from_config(
    config: dict[str, Any], allowlist: list[AllowedEndpoint], secret: str | None
) -> OpcUaConnector:
    """The probe, browse and runtime must use exactly the same credential interpretation."""
    try:
        endpoint = str(config["endpoint"])
        opc.host(endpoint)
        secure = opc.secure_profile(config.get("security_mode"), config.get("security_policy"))
        identity = None
        if secure:
            if config.get("username") or config.get("allow_insecure") or not config.get("anonymous", True):
                raise opc.ProfileError("The encrypted OPC UA profile requires an anonymous user.")
            identity = opc.load_identity(endpoint, secret)
            if identity.public() != config.get("certificate"):
                raise opc.ProfileError("The OPC UA credential does not match the configured certificate pins.")
        elif (secret or "").startswith(opc.PREFIX) or config.get("certificate"):
            raise opc.ProfileError("A protected OPC UA connection cannot be downgraded.")
    except opc.ProfileError as exc:
        raise ConnectorError("SECURITY", str(exc)) from None
    username = str(config.get("username") or "") or None
    return OpcUaConnector(
        endpoint, allowlist, timeout_s=max(int(config.get("timeout_ms") or 4000), 200) / 1000,
        security_mode=config.get("security_mode"), security_policy=config.get("security_policy"),
        username=username, password=secret if username and not config.get("anonymous") else None,
        identity=identity,
    )


def _status_name(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    try:
        return ua.StatusCode(code).name if code is not None else type(exc).__name__
    except Exception:  # noqa: BLE001 - unknown status codes have no name
        return type(exc).__name__


def translate(exc: BaseException, endpoint: str) -> ConnectorError:
    if isinstance(exc, ConnectorError):
        return exc
    name = _status_name(exc)
    if name in _AUTH_STATUS:
        return ConnectorError("AUTH", f"OPC UA server rejected the user identity ({name}).")
    if name in _SECURITY_STATUS:
        return ConnectorError("SECURITY", f"OPC UA server rejected the security profile ({name}).")
    if isinstance(exc, asyncio.TimeoutError):
        return ConnectorError("TIMEOUT", f"OPC UA server {endpoint} did not answer in time.")
    if isinstance(exc, (OSError, ConnectionError)):
        return ConnectorError("NETWORK", f"Cannot reach OPC UA server {endpoint}.")
    if isinstance(exc, ua.UaStatusCodeError):
        return ConnectorError("PROTOCOL", f"OPC UA request failed ({name}).")
    return ConnectorError("PROTOCOL", f"OPC UA request failed ({type(exc).__name__}).")


class OpcUaConnector:
    can_write = False

    def __init__(
        self,
        endpoint: str,
        allowlist: list[AllowedEndpoint],
        timeout_s: float = 4.0,
        *,
        security_mode: Any = "None",
        security_policy: Any = "None",
        username: str | None = None,
        password: str | None = None,
        watchdog_s: float | None = None,
        identity: opc.Identity | None = None,
    ) -> None:
        assert_url(endpoint, allowlist)
        try:
            secure = opc.secure_profile(security_mode, security_policy)
        except opc.ProfileError as exc:
            raise ConnectorError("SECURITY", str(exc)) from None
        if secure != (identity is not None) or (secure and (username or password)):
            raise ConnectorError("SECURITY", "The OPC UA profile and credential type do not match.")
        self._identity = identity
        self.endpoint = endpoint
        self.timeout_s = timeout_s
        self.username = username or None
        self.password = password
        self.watchdog_s = watchdog_s if watchdog_s is not None else max(WATCHDOG_MIN_S, float(timeout_s))
        self.client: Client | None = None
        self.generation = 0
        self._lost = False
        self._read_timeouts = 0
        self._lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        valid = self._identity is None or datetime.now(timezone.utc) < self._identity.expires
        return valid and self.client is not None and not self._lost and self.client.uaclient.state is UaClientState.CONNECTED

    async def connect(self) -> None:
        client = Client(url=self.endpoint, timeout=self.timeout_s, watchdog_intervall=self.watchdog_s)
        if self.username:
            client.set_user(self.username)
            if self.password:
                client.set_password(self.password)

        async def _lost(exc: Exception) -> None:
            logger.warning("OPC UA session to %s lost: %r", self.endpoint, exc)
            self._lost = True

        client.connection_lost_callback = _lost
        identity = self._identity
        if identity is not None:
            if datetime.now(timezone.utc) >= identity.expires:
                raise ConnectorError("SECURITY", "An OPC UA application certificate has expired.")
            client.application_uri = identity.client_uri

            async def verify_server(_certificate: Any, app: Any) -> None:
                # asyncua verifies the peer against the pinned DER before invoking this callback.
                if app.ApplicationUri != identity.server_uri:
                    raise ConnectorError("SECURITY", "The OPC UA server application URI does not match the certificate.")

            client.certificate_validator = verify_server
            try:
                await client.set_security(
                    SecurityPolicyBasic256Sha256, identity.client, identity.key,
                    server_certificate=identity.server, mode=ua.MessageSecurityMode.SignAndEncrypt,
                )
            except Exception:
                raise ConnectorError("SECURITY", "The OPC UA certificate or key could not be loaded.") from None
        try:
            await bounded(client.connect(), timeout=self.timeout_s * CONNECT_FACTOR)
        except asyncio.CancelledError:
            await _quiet_disconnect(client)
            raise
        except Exception as exc:  # noqa: BLE001 - asyncua raises many types; translated below
            await _quiet_disconnect(client)
            if identity and isinstance(exc, ua.UaError) and "certificate mismatch" in str(exc).lower():
                raise ConnectorError("SECURITY", "The OPC UA server certificate is not trusted.") from None
            raise translate(exc, self.endpoint) from exc
        self.client = client
        self._lost = False
        self._read_timeouts = 0
        self.generation += 1

    async def ensure_connected(self) -> Client:
        async with self._lock:
            if not self.connected:
                await self.close()
                await self.connect()
            assert self.client is not None
            return self.client

    async def read_values(self, node_ids: list[str]) -> list[dict[str, Any]]:
        """Read all nodes in one Read service call. Per-node status gives per-node quality."""
        rows: list[dict[str, Any]] = []
        valid: list[tuple[int, ua.NodeId]] = []
        for index, node_id in enumerate(node_ids):
            rows.append({"node_id": node_id, "value": None, "quality": "BAD", "source_time": None, "error_code": None, "error": None})
            try:
                valid.append((index, ua.NodeId.from_string(node_id)))
            except Exception:  # noqa: BLE001 - asyncua raises several types for malformed ids
                rows[index]["error_code"] = "ADDRESS"
                rows[index]["error"] = "NodeId is not valid."
        if not valid:
            return rows
        client = await self.ensure_connected()
        params = ua.ReadParameters()
        params.TimestampsToReturn = ua.TimestampsToReturn.Both
        for _, nodeid in valid:
            item = ua.ReadValueId()
            item.NodeId = nodeid
            item.AttributeId = ua.AttributeIds.Value
            params.NodesToRead.append(item)
        try:
            values = await client.uaclient.read(params)
        except Exception as exc:  # noqa: BLE001 - asyncua raises many types; translated below
            if self._session_broken(exc):
                self._lost = True
            raise translate(exc, self.endpoint) from exc
        self._read_timeouts = 0
        for (index, _), data in zip(valid, values):
            rows[index].update(data_value_row(data))
        return rows

    def _session_broken(self, exc: BaseException) -> bool:
        """Reset the session only for transport-level failures, not for one slow or refused read.

        A service fault (``UaStatusCodeError``, e.g. BadTooManyOperations) leaves the secure channel
        intact; one timeout under CPU load is retried on the same session. Two consecutive timeouts,
        a socket error, or a client that is no longer CONNECTED do reset it (handshake is expensive:
        ~10 s measured in the starved acquisition process versus a 16 ms read).
        """
        client = self.client
        if client is None or client.uaclient.state is not UaClientState.CONNECTED:
            return True
        if isinstance(exc, ua.UaStatusCodeError):
            return False
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            self._read_timeouts += 1
            return self._read_timeouts >= MAX_READ_TIMEOUTS_BEFORE_RESET
        return True  # socket errors and anything unknown: re-open the session

    async def subscribe(
        self,
        node_ids: list[str],
        on_change: Callable[[str, dict[str, Any]], None],
        period_ms: int = 250,
    ) -> tuple[Any, list[str]]:
        """Create one subscription for ``node_ids``. ``on_change(node_id, row)`` runs in the loop."""
        client = await self.ensure_connected()
        handler = _ChangeHandler(on_change, self)
        # The library's default keepalive is tied to the session lifetime.
        # Request a Publish response on quiet cycles too, so the consumer can
        # distinguish a stable node from a stalled subscription.
        params = ua.CreateSubscriptionParameters()
        params.RequestedPublishingInterval = max(50, int(period_ms))
        params.RequestedLifetimeCount = 10000
        params.RequestedMaxKeepAliveCount = 1
        params.MaxNotificationsPerPublish = 10000
        params.PublishingEnabled = True
        subscription = None
        try:
            subscription = await client.create_subscription(params, handler)
            nodes = [client.get_node(ua.NodeId.from_string(node_id)) for node_id in node_ids]
            results = await subscription.subscribe_data_change(nodes, queuesize=1)
        except asyncio.CancelledError:
            await self.unsubscribe(subscription)
            raise
        except Exception as exc:  # noqa: BLE001 - asyncua raises many types; translated below
            await self.unsubscribe(subscription)
            raise translate(exc, self.endpoint) from exc
        failed = [node_ids[i] for i, handle in enumerate(results) if isinstance(handle, ua.StatusCode)]
        if failed:
            logger.warning("OPC UA could not monitor %d node(s) on %s: %s", len(failed), self.endpoint, failed[:5])
        return subscription, failed

    async def unsubscribe(self, subscription: Any) -> None:
        if subscription is None or not self.connected:
            return
        try:
            await subscription.delete()
        except Exception as exc:  # noqa: BLE001 - deleting on a dying session is best effort
            logger.info("OPC UA subscription delete on %s failed: %r", self.endpoint, exc)

    async def browse_children(self, node_id: str) -> list[dict[str, Any]]:
        client = await self.ensure_connected()
        try:
            node = client.get_node(node_id)
            children = await node.get_children()
        except Exception as exc:  # noqa: BLE001 - translated below
            raise ConnectorError("ADDRESS", f"Cannot browse OPC UA node '{node_id}'.") from exc
        results: list[dict[str, Any]] = []
        for child in children[:100]:
            try:
                b_name = await child.read_browse_name()
                d_name = await child.read_display_name()
                n_class = await child.read_node_class()
                grandkids = await child.get_children()
            except Exception as exc:  # noqa: BLE001 - one unreadable child must not hide the others
                logger.info("OPC UA browse skipped %s: %r", child.nodeid.to_string(), exc)
                continue
            results.append(
                {
                    "node_id": child.nodeid.to_string(),
                    "browse_name": getattr(b_name, "Name", None) or str(b_name),
                    "display_name": getattr(d_name, "Text", None) or str(d_name),
                    "node_class": getattr(n_class, "name", None) or str(n_class),
                    "has_children": len(grandkids) > 0,
                }
            )
        return results

    async def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            await _quiet_disconnect(client)


class _ChangeHandler:
    def __init__(self, on_change: Callable[[str, dict[str, Any]], None], owner: OpcUaConnector) -> None:
        self.on_change = on_change
        self.owner = owner

    def datachange_notification(self, node: Any, val: Any, data: Any) -> None:
        del val
        arrival = now_iso()
        data_value = getattr(getattr(data, "monitored_item", None), "Value", None)
        row = data_value_row(data_value) if data_value is not None else {"value": None, "quality": "BAD", "source_time": None}
        row["received_time"] = arrival
        try:
            self.on_change(node.nodeid.to_string(), row)
        except Exception:  # noqa: BLE001 - a consumer bug must not kill the asyncua dispatcher
            logger.exception("OPC UA change handler failed")

    def status_change_notification(self, status: Any) -> None:
        logger.warning("OPC UA subscription status on %s: %s", self.owner.endpoint, status)
        self.owner._lost = True


def data_value_row(data: Any) -> dict[str, Any]:
    status = getattr(data, "StatusCode", None)
    good = status is None or _is_good(status)
    uncertain = status is not None and _is_uncertain(status)
    variant = getattr(data, "Value", None)
    value = _plain(getattr(variant, "Value", None)) if variant is not None else None
    if variant is not None and getattr(variant, "VariantType", None) == ua.VariantType.Float:
        value = _float32(value)
    source = getattr(data, "SourceTimestamp", None)
    row: dict[str, Any] = {
        "value": value if (good or uncertain) else None,
        "quality": "GOOD" if good else ("UNCERTAIN" if uncertain else "BAD"),
        "source_time": iso_ms(source) if isinstance(source, datetime) else None,
        "error_code": None if (good or uncertain) else "OPC_STATUS",
        "error": None if (good or uncertain) else f"OPC UA status {getattr(status, 'name', status)}",
    }
    return row


def _is_good(status: Any) -> bool:
    try:
        return bool(status.is_good())
    except AttributeError:
        return "Good" in str(status)


def _is_uncertain(status: Any) -> bool:
    try:
        return bool(status.is_uncertain())
    except AttributeError:
        return "Uncertain" in str(status)


def _float32(value: Any) -> Any:
    """OPC UA Float is single precision: report 321.4, not widened float64 noise."""
    if isinstance(value, float):
        return shortest_float32(value)
    if isinstance(value, list):
        return [_float32(item) for item in value]
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, datetime):
        return iso_ms(value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


async def _quiet_disconnect(client: Client) -> None:
    try:
        await bounded(client.disconnect(), timeout=3)
    except Exception as exc:  # noqa: BLE001 - the session is being discarded anyway
        logger.info("OPC UA disconnect: %r", exc)
