"""Transport boundary shared by key issuance and the external Data API."""

from __future__ import annotations

import os
from ipaddress import ip_address

from starlette.requests import HTTPConnection

from factorix.platform.errors import AppError


def _local_peer(request: HTTPConnection) -> bool:
    host = request.url.hostname or ""
    if not request.client or (host not in {"localhost", "127.0.0.1", "::1"} and not host.endswith(".localhost")):
        return False
    try:
        peer = ip_address(request.client.host)
        if peer.is_loopback:
            return True
        # An explicit operator decision for local-only relays, such as a Docker bridge.
        raw = os.environ.get("FACTORIX_INTEGRATION_LOOPBACK_RELAYS", "")
        if not raw.strip():
            return False
        relays = {ip_address(item.strip()) for item in raw.split(",")}
        return peer in relays
    except ValueError:
        return False


def require_protected_transport(request: HTTPConnection) -> None:
    """Trust the server connection, never forwarded host or client headers."""
    secure, local = ("wss", "ws") if request.scope["type"] == "websocket" else ("https", "http")
    if request.url.scheme == secure or (request.url.scheme == local and _local_peer(request)):
        return
    raise AppError(403, "HTTPS_REQUIRED", "Use HTTPS or a verified local-only connection.")
