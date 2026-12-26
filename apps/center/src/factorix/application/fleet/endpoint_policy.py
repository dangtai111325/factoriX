"""SSRF-guarded endpoint validation, DNS pinning, and TLS fingerprint verification."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from factorix.platform.errors import AppError

MAX_IDENTITY_BYTES = 65536
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_CONNECT_TIMEOUT_S = 3.0
DEFAULT_READ_TIMEOUT_S = 5.0
DEFAULT_TOTAL_TIMEOUT_S = 10.0

_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

RequesterHook = Callable[..., Awaitable[tuple[int, dict[str, Any], str | None]]]
_TEST_REQUESTER: RequesterHook | None = None


def set_test_requester(hook: RequesterHook | None) -> None:
    """Install/clear an in-process requester hook for deterministic multi-node tests."""
    global _TEST_REQUESTER
    _TEST_REQUESTER = hook


@dataclass(frozen=True)
class ResolvedTarget:
    url: str
    hostname: str
    port: int
    pinned_ip: str
    resolved_ips: tuple[str, ...]
    host_header: str


def _parse_allowlist() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    raw = os.environ.get("FACTORIX_MANAGEMENT_NETWORKS", "").strip()
    if not raw:
        return ()
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            nets.append(ipaddress.ip_network(cleaned, strict=False))
        except ValueError as exc:
            raise AppError(
                500,
                "INVALID_MANAGEMENT_NETWORK_CONFIG",
                f"Invalid FACTORIX_MANAGEMENT_NETWORKS entry '{cleaned}'.",
            ) from exc
    return tuple(nets)


def _allow_loopback_peers() -> bool:
    return os.environ.get("FACTORIX_ALLOW_LOOPBACK_PEERS", "").strip() in {"1", "true", "TRUE", "yes"}


def _is_control_or_space(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def normalize_fingerprint(fp: str | None, *, field_name: str = "tls_fingerprint") -> str | None:
    if fp is None:
        return None
    cleaned = fp.strip().lower().replace(":", "").replace(" ", "")
    if not cleaned:
        return None
    if len(cleaned) != 64 or any(c not in "0123456789abcdef" for c in cleaned):
        raise AppError(
            422,
            "INVALID_FINGERPRINT",
            "TLS certificate SHA-256 fingerprint must be 64 hexadecimal characters.",
            field_errors={field_name: "Must be a valid SHA-256 hex fingerprint."},
        )
    return cleaned


def parse_host_port(host: str, port: int = 8443) -> tuple[str, str]:
    """Validate host (IPv4/IPv6/DNS) and port (1..65535); return (clean_host, https_base_url)."""
    raw = (host or "").strip()
    if (
        not raw
        or len(raw) > 253
        or _is_control_or_space(raw)
        or "://" in raw
        or "/" in raw
        or "?" in raw
        or "#" in raw
        or "@" in raw
    ):
        raise AppError(
            422,
            "INVALID_HOST",
            "Host must be an IPv4, IPv6, or DNS hostname without scheme, path, credentials, or query.",
            field_errors={"host": "Invalid host or IP address."},
        )
    if not isinstance(port, int) or port < 1 or port > 65535:
        raise AppError(
            422,
            "INVALID_PORT",
            "Port must be between 1 and 65535.",
            field_errors={"port": "Port must be 1–65535."},
        )

    unbracketed = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if not unbracketed:
        raise AppError(422, "INVALID_HOST", "Invalid host.", field_errors={"host": "Invalid host."})

    try:
        ip = ipaddress.ip_address(unbracketed)
        formatted_host = f"[{ip}]" if ip.version == 6 else str(ip)
        return str(ip), f"https://{formatted_host}:{port}"
    except ValueError:
        pass

    # IDNA normalize DNS hostname
    if unbracketed.startswith(".") or unbracketed.endswith(".") or ".." in unbracketed or ":" in unbracketed:
        raise AppError(
            422,
            "INVALID_HOST",
            "Hostname contains invalid separators or port suffix; enter port in the Port field.",
            field_errors={"host": "Enter only host/IP without port."},
        )
    try:
        ascii_host = unbracketed.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise AppError(422, "INVALID_HOST", "Invalid internationalized hostname.", field_errors={"host": "Invalid host."}) from exc
    return ascii_host, f"https://{ascii_host}:{port}"


def validate_peer_https_url(url: str, *, field_name: str = "endpoint") -> str:
    """Validate an HTTPS peer URL cleanly without userinfo, query, fragment, or redirects."""
    cleaned = (url or "").strip()
    if not cleaned or len(cleaned) > 255 or _is_control_or_space(cleaned):
        raise AppError(422, "INVALID_ENDPOINT", "Endpoint must be a valid https:// URL.", field_errors={field_name: "Invalid URL."})
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AppError(
            422,
            "INVALID_ENDPOINT",
            "Remote peer endpoint must use https:// with no credentials, query, or fragment.",
            field_errors={field_name: "Use https://host[:port] with no credentials, query, or fragment."},
        )
    hostname = parsed.hostname
    if not hostname:
        raise AppError(422, "INVALID_ENDPOINT", "Missing hostname in endpoint URL.", field_errors={field_name: "Missing hostname."})
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise AppError(422, "INVALID_ENDPOINT", "Invalid port in endpoint URL.", field_errors={field_name: "Invalid port."}) from exc
    if port < 1 or port > 65535:
        raise AppError(422, "INVALID_ENDPOINT", "Port must be 1–65535.", field_errors={field_name: "Port must be 1–65535."})
    base_path = parsed.path.rstrip("/")
    if base_path and "//" in base_path:
        raise AppError(422, "INVALID_ENDPOINT", "Malformed path in endpoint URL.", field_errors={field_name: "Malformed path."})
    try:
        ip = ipaddress.ip_address(hostname)
        host_part = f"[{ip}]" if ip.version == 6 else str(ip)
    except ValueError:
        host_part = hostname.encode("idna").decode("ascii").lower()
    return f"https://{host_part}:{port}{base_path}"


def _check_ip_allowed(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_loopback: bool,
    allowlist: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> None:
    if ip in _METADATA_IPS or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise AppError(422, "ENDPOINT_FORBIDDEN", f"Address {ip} is reserved and not permitted for peer communication.")
    if ip.is_loopback:
        explicit_loopback_allow = any(ip in net for net in allowlist)
        if not (allow_loopback or explicit_loopback_allow):
            raise AppError(422, "ENDPOINT_FORBIDDEN", "Loopback peer addresses are disabled unless explicitly allowed.")
        return
    if allowlist and not any(ip in net for net in allowlist):
        raise AppError(422, "ENDPOINT_NOT_ALLOWED", f"Address {ip} is outside the configured management networks.")


def resolve_and_check_target(url: str, *, allow_loopback: bool | None = None, field_name: str = "endpoint") -> ResolvedTarget:
    """Validate URL, resolve DNS, enforce SSRF policy on every returned address, and pin IP."""
    normalized = validate_peer_https_url(url, field_name=field_name)
    parsed = urlsplit(normalized)
    hostname = parsed.hostname or ""
    port = parsed.port or 443
    allow_lb = _allow_loopback_peers() if allow_loopback is None else allow_loopback
    allowlist = _parse_allowlist()

    try:
        literal = ipaddress.ip_address(hostname)
        _check_ip_allowed(literal, allow_loopback=allow_lb, allowlist=allowlist)
        host_header = f"[{literal}]:{port}" if literal.version == 6 else f"{literal}:{port}"
        return ResolvedTarget(normalized, hostname, port, str(literal), (str(literal),), host_header)
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError(502, "PEER_DNS_FAILED", f"Could not resolve peer hostname '{hostname}'.") from exc

    resolved_ips: list[str] = []
    for _, _, _, _, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        _check_ip_allowed(ip_obj, allow_loopback=allow_lb, allowlist=allowlist)
        if str(ip_obj) not in resolved_ips:
            resolved_ips.append(str(ip_obj))

    if not resolved_ips:
        raise AppError(502, "PEER_DNS_FAILED", f"No usable IP addresses resolved for '{hostname}'.")

    return ResolvedTarget(normalized, hostname, port, resolved_ips[0], tuple(resolved_ips), f"{hostname}:{port}")


async def _read_leaf_cert_der(target: ResolvedTarget, *, connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_S) -> bytes:
    """Open a bare TLS handshake (no HTTP bytes sent) to obtain the leaf certificate DER."""
    probe_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    probe_ctx.check_hostname = False
    probe_ctx.verify_mode = ssl.CERT_NONE
    # When connecting to pinned IP for a DNS hostname, send DNS SNI so virtual hosts serve right cert
    sni: str | None = target.hostname
    try:
        ipaddress.ip_address(target.hostname)
        sni = None
    except ValueError:
        pass
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(target.pinned_ip, target.port, ssl=probe_ctx, server_hostname=sni),
            timeout=connect_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise AppError(504, "PEER_TIMEOUT", f"Timed out connecting to {target.hostname}:{target.port}.") from exc
    except OSError as exc:
        raise AppError(502, "PEER_UNREACHABLE", f"Could not reach {target.hostname}:{target.port}. Check LAN/firewall/application.") from exc
    try:
        ssl_obj = writer.get_extra_info("ssl_object")
        if ssl_obj is None:
            raise AppError(502, "TLS_HANDSHAKE_FAILED", "TLS socket did not establish encryption.")
        der = ssl_obj.getpeercert(binary_form=True)
        if not der:
            raise AppError(502, "TLS_HANDSHAKE_FAILED", "Peer presented no X.509 certificate.")
        return bytes(der)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        del reader


async def fetch_peer_json(
    endpoint_url: str,
    path: str,
    *,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected_fingerprint: str | None = None,
    before_send: Callable[[], None] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    timeout_s: float = DEFAULT_TOTAL_TIMEOUT_S,
) -> tuple[int, dict[str, Any], str]:
    """Call peer HTTP endpoint over pinned TLS, failing closed before sending secrets if cert disagrees.

    Returns ``(status_code, decoded_json, observed_sha256_fingerprint)``.
    """
    target = resolve_and_check_target(endpoint_url)
    full_path = f"{urlsplit(target.url).path.rstrip('/')}/{path.lstrip('/')}"
    exp_fp = normalize_fingerprint(expected_fingerprint) if expected_fingerprint else None

    if _TEST_REQUESTER is not None:
        if before_send is not None:
            before_send()
        status, payload, observed = await _TEST_REQUESTER(
            target.url,
            full_path,
            method=method.upper(),
            json_body=json_body,
            headers=headers or {},
            expected_fingerprint=exp_fp,
        )
        observed_fp = normalize_fingerprint(observed) or ("0" * 64)
        if exp_fp and not hmac.compare_digest(observed_fp, exp_fp):
            raise AppError(
                502,
                "TLS_FINGERPRINT_MISMATCH",
                "Peer certificate fingerprint does not match trusted binding; request aborted before sending credentials.",
            )
        return status, payload, observed_fp

    der_bytes = await _read_leaf_cert_der(target, connect_timeout=min(DEFAULT_CONNECT_TIMEOUT_S, timeout_s))
    observed_fp = hashlib.sha256(der_bytes).hexdigest()
    if exp_fp and not hmac.compare_digest(observed_fp, exp_fp):
        raise AppError(
            502,
            "TLS_FINGERPRINT_MISMATCH",
            "Peer certificate fingerprint does not match trusted binding; check Edge fingerprint out-of-band.",
        )

    # Pin httpx to the exact verified leaf certificate using CERT_REQUIRED (no verify=False).
    pem_cert = ssl.DER_cert_to_PEM_cert(der_bytes)
    pinned_ctx = ssl.create_default_context(cadata=pem_cert)
    pinned_ctx.check_hostname = False
    pinned_ctx.verify_mode = ssl.CERT_REQUIRED

    req_headers = {"Host": target.host_header, **(headers or {})}
    pinned_host = f"[{target.pinned_ip}]" if ":" in target.pinned_ip else target.pinned_ip
    pinned_base = f"https://{pinned_host}:{target.port}"
    timeout_cfg = httpx.Timeout(connect=DEFAULT_CONNECT_TIMEOUT_S, read=min(DEFAULT_READ_TIMEOUT_S, timeout_s), write=DEFAULT_READ_TIMEOUT_S, pool=DEFAULT_CONNECT_TIMEOUT_S)

    try:
        async with httpx.AsyncClient(base_url=pinned_base, verify=pinned_ctx, timeout=timeout_cfg, follow_redirects=False) as client:
            # Stamp time-sensitive payloads after DNS, certificate probing and client setup.
            if before_send is not None:
                before_send()
            resp = await client.request(method.upper(), full_path, json=json_body, headers=req_headers)
    except httpx.TimeoutException as exc:
        raise AppError(504, "PEER_TIMEOUT", f"Timed out communicating with {target.hostname}:{target.port}.") from exc
    except httpx.HTTPError as exc:
        raise AppError(502, "PEER_UNREACHABLE", f"TLS request to {target.hostname}:{target.port} failed: {exc}") from exc

    if resp.is_redirect:
        raise AppError(502, "PEER_REDIRECT_REFUSED", "Peer returned an HTTP redirect, which is disallowed.")
    if len(resp.content) > max_bytes:
        raise AppError(413, "PEER_RESPONSE_TOO_LARGE", "Peer response exceeded size limit.")

    try:
        data = resp.json() if resp.content else {}
    except ValueError as exc:
        raise AppError(502, "PEER_INVALID_JSON", "Peer returned malformed JSON.") from exc
    if not isinstance(data, dict):
        raise AppError(502, "PEER_INVALID_JSON", "Peer response must be a JSON object.")

    return resp.status_code, data, observed_fp
