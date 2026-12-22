"""TLS-pinned transport for the dedicated Edge-to-Center Live protocol."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit, urlunsplit

from websockets.asyncio.client import ClientConnection, connect

from factorix.application.fleet.endpoint_policy import (
    DEFAULT_CONNECT_TIMEOUT_S,
    _read_leaf_cert_der,
    normalize_fingerprint,
    resolve_and_check_target,
)
from factorix.platform.errors import AppError

LIVE_PATH = "/api/v1/replication/live"
LIVE_FRAME_BYTES = 256 * 1024


def _verify_pin(der: bytes | None, expected: str) -> None:
    if der is None or not hmac.compare_digest(hashlib.sha256(der).hexdigest(), expected):
        raise AppError(502, "TLS_FINGERPRINT_MISMATCH", "Live peer certificate does not match the trusted binding.")


async def connect_live_peer(endpoint: str, fingerprint: str, token: str) -> ClientConnection:
    """Dial only a policy-approved address; verify the actual socket before sending the bearer."""
    expected = normalize_fingerprint(fingerprint)
    if expected is None:
        raise AppError(422, "INVALID_FINGERPRINT", "Live replication requires a trusted peer fingerprint.")
    target = await asyncio.to_thread(resolve_and_check_target, endpoint)
    der = await _read_leaf_cert_der(target)
    _verify_pin(der, expected)
    context = ssl.create_default_context(cadata=ssl.DER_cert_to_PEM_cert(der))
    context.check_hostname = False  # Exact certificate pin authenticates intentionally self-signed peers.

    class PinnedConnection(ClientConnection):
        async def handshake(self, additional_headers=None, user_agent_header=None) -> None:
            tls = self.transport.get_extra_info("ssl_object")
            _verify_pin(tls.getpeercert(binary_form=True) if tls else None, expected)
            await super().handshake(additional_headers, user_agent_header)

    parsed = urlsplit(target.url)
    uri = urlunsplit(("wss", parsed.netloc, parsed.path.rstrip("/") + LIVE_PATH, "", ""))
    ip = ipaddress.ip_address(target.pinned_ip)
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        async with asyncio.timeout(DEFAULT_CONNECT_TIMEOUT_S):
            await asyncio.get_running_loop().sock_connect(sock, (target.pinned_ip, target.port))
        # Passing an already-connected socket also disables redirect following in websockets.
        return await connect(
            uri, sock=sock, ssl=context, server_hostname=target.hostname, proxy=None,
            open_timeout=DEFAULT_CONNECT_TIMEOUT_S, close_timeout=2,
            additional_headers={"Authorization": f"Bearer {token}"},
            compression=None, max_size=LIVE_FRAME_BYTES, max_queue=2,
            create_connection=PinnedConnection,
        )
    except BaseException:
        sock.close()
        raise
