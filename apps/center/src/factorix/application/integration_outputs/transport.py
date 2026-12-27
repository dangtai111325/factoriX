"""TLS output transports. Resolve and pin every attempt to an explicitly allowed endpoint."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import math
import os
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import paho.mqtt.client as mqtt

from factorix.platform.errors import AppError

from .wire_v1 import MAX_BODY

MAX_RESPONSE = 16 * 1024
TIMEOUT = 5.0


@dataclass(frozen=True)
class Destination:
    url: str
    host: str
    port: int


@dataclass(frozen=True)
class Result:
    status: str
    reason: str | None = None
    http_status: int | None = None
    retry_after: int | None = None


def _forbidden() -> AppError:
    return AppError(422, "OUTPUT_ENDPOINT_FORBIDDEN", "Destination is outside the approved TLS endpoint policy.")


def parse_endpoint(kind: str, endpoint: str) -> Destination:
    if not endpoint or len(endpoint) > 512 or any(ch.isspace() or ord(ch) < 33 or ord(ch) == 127 for ch in endpoint):
        raise _forbidden()
    try:
        url = urlsplit(endpoint)
        host = url.hostname or ""
        port = url.port if url.port is not None else (443 if kind == "webhook" else 8883)
    except ValueError:
        raise _forbidden() from None
    if (
        kind not in {"webhook", "mqtt"} or url.scheme != ("https" if kind == "webhook" else "mqtts")
        or not host or not 1 <= port <= 65535 or "@" in url.netloc or url.query or url.fragment
        or any(char in endpoint for char in ("?", "#", "\\", "%"))
        or host in {"localhost", "metadata.google.internal"} or host.endswith((".localhost", ".internal"))
        or not re.fullmatch(r"[A-Za-z0-9.:-]+", host)
        or (kind == "mqtt" and url.path not in {"", "/"})
        or ".." in url.path or "//" in url.path
    ):
        raise _forbidden()
    return Destination(endpoint, host, port)


def _ip(raw: str):
    try:
        value = ipaddress.ip_address(raw)
    except ValueError:
        raise _forbidden() from None
    if (
        value.is_loopback or value.is_link_local or value.is_multicast or value.is_unspecified or value.is_reserved
        or value == ipaddress.ip_address("fd00:ec2::254") or getattr(value, "ipv4_mapped", None) is not None
        or getattr(value, "scope_id", None) is not None or raw in {"100.100.100.200", "168.63.129.16"}
    ):
        raise _forbidden()
    return value


def _allowed(destination: Destination) -> set:
    raw = os.environ.get("FACTORIX_INTEGRATION_EGRESS", "")
    if not raw.strip():
        raise _forbidden()
    allowed = set()
    for item in raw.split(","):
        authority, sep, address = item.strip().partition("=")
        if not sep or not authority or not address:
            raise _forbidden()
        parsed = parse_endpoint("webhook", "https://" + authority)
        if urlsplit(parsed.url).path or not authority.endswith(":" + str(parsed.port)):
            raise _forbidden()
        ip = _ip(address)
        if (parsed.host, parsed.port) == (destination.host, destination.port):
            allowed.add(ip)
    if not allowed:
        raise _forbidden()
    return allowed


async def resolve(destination: Destination) -> str:
    allowed = _allowed(destination)
    try:
        answers = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(destination.host, destination.port, type=socket.SOCK_STREAM),
            timeout=2,
        )
    except (OSError, TimeoutError):
        raise AppError(503, "OUTPUT_DNS_UNAVAILABLE", "Could not verify the destination.") from None
    addresses = [_ip(row[4][0]) for row in answers]
    if not addresses or not set(addresses) <= allowed:
        raise _forbidden()
    return str(addresses[0])


def webhook_headers(
    secret: str, raw_body: bytes, event_id: UUID, delivery_id: UUID, attempt_id: UUID, timestamp: int,
) -> dict[str, str]:
    stamp = str(timestamp)
    mac = hmac.new(secret.encode("utf-8"), stamp.encode("ascii") + b"." + raw_body, hashlib.sha256)
    return {
        "Content-Type": "application/json", "X-Factorix-Event-Id": str(event_id),
        "X-Factorix-Delivery-Id": str(delivery_id), "X-Factorix-Attempt-Id": str(attempt_id),
        "X-Factorix-Timestamp": stamp, "X-Factorix-Signature": "v1=" + mac.hexdigest(),
    }


def _retry_after(value: str | None) -> int | None:
    """RFC 9110 §10.2.3, using the existing 300-second delivery policy cap."""
    if not value or len(value) > 128:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        return min(300, int(value))
    try:
        stamp = parsedate_to_datetime(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)  # HTTP asctime form.
        return min(300, max(0, math.ceil(stamp.timestamp() - time.time())))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _http_status(code: int, retry_after: str | None = None) -> Result:
    if 200 <= code < 300:
        return Result("SUCCESS", http_status=code)
    if code in {408, 429} or 500 <= code < 600:
        return Result("RETRY", "HTTP_RETRY", code, _retry_after(retry_after))
    return Result("FAILED", "HTTP_REJECTED", code)


def _tls_context() -> ssl.SSLContext:
    """Limit any private CA to outbound integrations and retain hostname verification."""
    path = os.environ.get("FACTORIX_INTEGRATION_CA_FILE")
    if path is None:
        return ssl.create_default_context()
    if not os.path.isabs(path):
        raise ssl.SSLError("Invalid integration CA path.")
    try:
        return ssl.create_default_context(cafile=path)
    except OSError:
        raise ssl.SSLError("Could not load integration CA.") from None


async def _webhook(destination: Destination, pin: str, raw: bytes, headers: dict) -> Result:
    headers = {**headers, "Host": urlsplit(destination.url).netloc}
    url = httpx.URL(destination.url).copy_with(host=pin)
    timeout = httpx.Timeout(TIMEOUT, connect=2.0)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False, verify=_tls_context()) as client:
        async with client.stream(
            "POST", url, content=raw, headers=headers, extensions={"sni_hostname": destination.host},
        ) as response:
            length = response.headers.get("content-length", "")
            if length.isdigit() and (len(length) > 9 or int(length) > MAX_RESPONSE):
                return Result("FAILED", "RESPONSE_TOO_LARGE", response.status_code)
            size = 0
            async for part in response.aiter_raw():
                size += len(part)
                if size > MAX_RESPONSE:
                    return Result("FAILED", "RESPONSE_TOO_LARGE", response.status_code)
            return _http_status(response.status_code, response.headers.get("retry-after"))


class _PinnedMQTT(mqtt.Client):
    """Keep the DNS identity for SNI and certificate checks while connecting to the verified IP."""

    def __init__(self, destination: Destination, pin: str, client_id: str):
        super().__init__(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=True,
                         protocol=mqtt.MQTTv311, reconnect_on_failure=False)
        self._pin = (pin, destination.port)
        self.connect_timeout = 2.0
        self.tls_set_context(_tls_context())

    def _create_socket_connection(self):
        return socket.create_connection(self._pin, timeout=self.connect_timeout)


def _mqtt(destination: Destination, pin: str, topic: str, raw: bytes, output_id: UUID, credential: dict, qos: int = 1) -> Result:
    client = _PinnedMQTT(destination, pin, "fx-" + output_id.hex)
    if credential.get("username"):
        client.username_pw_set(credential["username"], credential["password"])
    connected = None
    unavailable = False

    def on_connect(_client, _userdata, _flags, reason, _props):
        nonlocal connected, unavailable
        connected = not reason.is_failure
        if not connected:
            # Paho v2 maps the MQTT 3.1.1 CONNACK return code to a reason code.
            unavailable = reason == mqtt.convert_connack_rc_to_reason_code(mqtt.CONNACK_REFUSED_SERVER_UNAVAILABLE)

    client.on_connect = on_connect
    deadline = time.monotonic() + TIMEOUT
    try:
        client.connect(destination.host, destination.port, keepalive=30)
        while connected is None and time.monotonic() < deadline:
            rc = client.loop(timeout=0.1)
            # A refused CONNACK can invoke on_connect and return a loop error
            # together. Keep the broker's explicit denial ahead of that error.
            if connected is False:
                break
            if rc != mqtt.MQTT_ERR_SUCCESS:
                return Result("RETRY", "BROKER_UNAVAILABLE")
        if connected is False:
            return Result("RETRY", "BROKER_UNAVAILABLE") if unavailable else Result("FAILED", "BROKER_REJECTED")
        if not connected:
            return Result("RETRY", "BROKER_TIMEOUT")
        result = client.publish(topic, raw, qos=qos, retain=False)
        while not result.is_published() and time.monotonic() < deadline:
            if client.loop(timeout=0.1) != mqtt.MQTT_ERR_SUCCESS:
                return Result("FAILED" if qos == 0 else "RETRY", "BROKER_UNAVAILABLE")
        if qos == 0:
            # Local send completion is the only evidence available without a PUBACK.
            return Result("SUCCESS", "BEST_EFFORT") if result.is_published() else Result("FAILED", "SEND_TIMEOUT")
        return Result("SUCCESS") if result.is_published() else Result("RETRY", "PUBACK_TIMEOUT")
    finally:
        client.disconnect()


async def deliver(output: dict, raw: bytes, credential: dict, event_id: UUID, delivery_id: UUID, attempt_id: UUID) -> Result:
    if len(raw) > MAX_BODY:
        return Result("FAILED", "PAYLOAD_TOO_LARGE")
    try:
        async with asyncio.timeout(TIMEOUT):
            target = parse_endpoint(output["kind"], output["endpoint"])
            pin = await resolve(target)
            if output["kind"] == "webhook":
                headers = webhook_headers(credential["secret"], raw, event_id, delivery_id, attempt_id, int(time.time()))
                return await _webhook(target, pin, raw, headers)
            qos = output.get("qos", 1)
            if qos not in (0, 1) or (qos == 0 and output.get("trigger") not in {"periodic", "change"}):
                return Result("FAILED", "INVALID_CONFIGURATION")
            return await asyncio.to_thread(_mqtt, target, pin, output["topic"], raw, output["id"], credential, qos)
    except AppError as exc:
        return Result("RETRY", "DNS_UNAVAILABLE") if exc.status == 503 else Result("FAILED", "ENDPOINT_DENIED")
    except (httpx.HTTPError, OSError) as exc:
        cause = exc
        seen = set()
        while cause and id(cause) not in seen:
            seen.add(id(cause))
            # Nonblocking TLS uses WANT_READ/WRITE for ordinary socket backpressure.
            # A timeout can retain these exceptions in its context after a valid handshake.
            if isinstance(cause, ssl.SSLError) and not isinstance(cause, (ssl.SSLWantReadError, ssl.SSLWantWriteError)):
                return Result("FAILED", "TLS_REJECTED")
            cause = cause.__cause__ or cause.__context__
        return Result("RETRY", "TRANSPORT_UNAVAILABLE")
    except (KeyError, TypeError, ValueError, RuntimeError):
        return Result("FAILED", "INVALID_CONFIGURATION")
