"""Shared OPC UA profile validation. The credential envelope never enters config_json."""
from __future__ import annotations

from base64 import b64decode
from dataclasses import dataclass
from datetime import datetime, timezone
from ipaddress import ip_address
import json
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID

PREFIX = "fx-opcua-v1:"
MAX_BUNDLE = 32768
SECURE = "SignAndEncrypt"
POLICY = "Basic256Sha256"


class ProfileError(ValueError):
    """Public diagnostic. Never interpolate a credential or untrusted input."""


def host(endpoint: str) -> str:
    try:
        parts = urlsplit(endpoint)
        valid = (parts.scheme == "opc.tcp" and parts.hostname and parts.username is None
                 and parts.password is None and parts.port != 0 and not parts.fragment
                 and not parts.query and not any(c.isspace() for c in endpoint))
    except ValueError:
        valid = False
    if not valid:
        raise ProfileError("Use an opc.tcp:// endpoint with a valid host and no embedded credentials.")
    return str(parts.hostname)


def secure_profile(mode: Any, policy: Any) -> bool:
    if mode == SECURE and policy == POLICY:
        return True
    if mode in (None, "None") and policy in (None, "None", "http://opcfoundation.org/UA/SecurityPolicy#None"):
        return False
    raise ProfileError("Unsupported OPC UA profile. Certificate sessions require SignAndEncrypt / Basic256Sha256.")


def _check_cert(cert: x509.Certificate, server_host: str | None) -> str:
    role = "server" if server_host else "client"
    now = datetime.now(timezone.utc)
    if now < cert.not_valid_before_utc or now >= cert.not_valid_after_utc:
        raise ProfileError(f"The OPC UA {role} certificate has expired or is not yet valid.")
    if cert.issuer != cert.subject:
        raise ProfileError(f"Only directly trusted self-signed OPC UA {role} certificates are supported.")
    cert.verify_directly_issued_by(cert)
    key = cert.public_key()
    if not isinstance(key, rsa.RSAPublicKey) or not 2048 <= key.key_size <= 4096 or not isinstance(
        cert.signature_hash_algorithm, hashes.SHA256
    ):
        raise ProfileError(f"The {role} certificate requires RSA 2048–4096 and SHA-256.")
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    uris = san.get_values_for_type(x509.UniformResourceIdentifier)
    if len(uris) != 1 or not uris[0] or not urlsplit(uris[0]).scheme:
        raise ProfileError(f"The {role} certificate must have one application URI.")
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    purpose = ExtendedKeyUsageOID.SERVER_AUTH if server_host else ExtendedKeyUsageOID.CLIENT_AUTH
    if not (usage.digital_signature and usage.key_encipherment and usage.data_encipherment and purpose in eku):
        raise ProfileError(f"The {role} certificate usage does not permit this OPC UA session.")
    if server_host:
        try:
            addr = ip_address(server_host)
        except ValueError:
            match = server_host.lower() in [item.lower() for item in san.get_values_for_type(x509.DNSName)]
        else:
            match = addr in san.get_values_for_type(x509.IPAddress)
        if not match:
            raise ProfileError("The OPC UA server certificate does not match the endpoint host.")
    return uris[0]


@dataclass(frozen=True, repr=False)
class Identity:
    client: bytes
    key: bytes
    server: bytes
    client_uri: str
    server_uri: str
    expires: datetime

    def public(self) -> dict[str, str]:
        def fingerprint(der: bytes) -> str:
            return x509.load_der_x509_certificate(der).fingerprint(hashes.SHA256()).hex()

        return {"client_sha256": fingerprint(self.client), "server_sha256": fingerprint(self.server),
                "expires": self.expires.isoformat()}


def load_identity(endpoint: str, credential: str | None) -> Identity:
    if not credential or not credential.startswith(PREFIX) or len(credential) > MAX_BUNDLE:
        raise ProfileError("Provide the OPC UA client certificate, private key and trusted server certificate together.")
    try:
        raw = json.loads(credential[len(PREFIX):])
        if not isinstance(raw, dict) or set(raw) != {"client", "key", "server"}:
            raise ProfileError("Incomplete OPC UA certificate bundle.")
        client, key, server = (b64decode(raw[name], validate=True) for name in ("client", "key", "server"))
        leaf = x509.load_der_x509_certificate(client)
        peer = x509.load_der_x509_certificate(server)
        private = serialization.load_der_private_key(key, password=None)
        if not isinstance(private, rsa.RSAPrivateKey) or private.public_key() != leaf.public_key():
            raise ProfileError("The private key does not match the OPC UA client certificate.")
        if leaf.public_key() == peer.public_key():
            raise ProfileError("Use separate identities for the OPC UA client and server.")
        return Identity(client, key, server, _check_cert(leaf, None), _check_cert(peer, host(endpoint)),
                        min(leaf.not_valid_after_utc, peer.not_valid_after_utc))
    except ProfileError:
        raise
    except Exception:
        raise ProfileError("Invalid OPC UA certificate, usage, signature or unencrypted DER key.") from None


def bind_identity(config: dict[str, Any], previous: dict[str, Any], credential: str | None) -> None:
    """Derive display metadata exclusively from validated credentials or a persisted binding."""
    config.pop("certificate", None)
    if config["security_mode"] != SECURE:
        if previous.get("security_mode") in (SECURE, "Sign") or (credential or "").startswith(PREFIX):
            raise ProfileError("A protected OPC UA connection cannot be downgraded.")
        return
    if credential:
        config["certificate"] = load_identity(config["endpoint"], credential).public()
        return
    if (previous.get("security_mode") != SECURE or not previous.get("certificate")
            or host(previous["endpoint"]) != host(config["endpoint"])):
        raise ProfileError("Save the full certificate bundle for this host before testing.")
    config["certificate"] = previous["certificate"]
