"""Per-installation X.509 TLS identity and SHA-256 fingerprint management."""

from __future__ import annotations

import ipaddress
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _cert_paths(data_dir: Path) -> tuple[Path, Path, Path]:
    tls_dir = data_dir / "tls"
    return tls_dir / "server.crt", tls_dir / "server.key", tls_dir / "fingerprint.sha256"


def cert_fingerprint(cert: x509.Certificate) -> str:
    """Return lowercase hex SHA-256 fingerprint of an X.509 certificate."""
    return cert.fingerprint(hashes.SHA256()).hex()


def read_tls_fingerprint(data_dir: Path | str | None) -> str | None:
    """Read existing certificate SHA-256 fingerprint without generating files."""
    if not data_dir:
        return None
    cert_path, _, _ = _cert_paths(Path(data_dir))
    if not cert_path.is_file():
        return None
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        return cert_fingerprint(cert)
    except Exception:
        return None


def _collect_sans() -> list[x509.GeneralName]:
    dns_names: set[str] = {"localhost"}
    ip_addrs: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = {
        ipaddress.ip_address("127.0.0.1"),
        ipaddress.ip_address("::1"),
    }

    hostname = (socket.gethostname() or "").strip()
    if hostname:
        dns_names.add(hostname)
        try:
            for _, _, _, _, sockaddr in socket.getaddrinfo(hostname, None):
                host_ip = str(sockaddr[0]).split("%", 1)[0]
                try:
                    ip_addrs.add(ipaddress.ip_address(host_ip))
                except ValueError:
                    pass
        except OSError:
            pass

    extra = os.environ.get("FACTORIX_TLS_EXTRA_SANS", "")
    for raw in extra.split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            ip_addrs.add(ipaddress.ip_address(item))
        except ValueError:
            dns_names.add(item)

    sans: list[x509.GeneralName] = [x509.DNSName(name) for name in sorted(dns_names)]
    sans.extend(x509.IPAddress(addr) for addr in sorted(ip_addrs, key=lambda a: (a.version, int(a))))
    return sans


def _atomic_write(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(data)
    if mode is not None and os.name != "nt":
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def _valid_existing_pair(cert_path: Path, key_path: Path) -> str | None:
    if not (cert_path.is_file() and key_path.is_file()):
        return None
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if cert.public_key().public_numbers() != key.public_key().public_numbers():  # type: ignore[union-attr]
            return None
        return cert_fingerprint(cert)
    except Exception:
        return None


def ensure_tls_identity(
    data_dir: Path | str,
    installation_id: str | None = None,
) -> tuple[Path, Path, str]:
    """Ensure self-signed ECDSA P-256 TLS cert + key exist under `{data_dir}/tls/` and return paths + SHA-256 hex."""
    base = Path(data_dir)
    cert_path, key_path, fp_path = _cert_paths(base)

    existing_fp = _valid_existing_pair(cert_path, key_path)
    if existing_fp is not None:
        if not fp_path.is_file():
            _atomic_write(fp_path, (existing_fp + "\n").encode("utf-8"))
        return cert_path, key_path, existing_fp

    private_key = ec.generate_private_key(ec.SECP256R1())
    cn_suffix = (installation_id or "node").strip()[:16] or "node"
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FactoriX"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"factorix-{cn_suffix}"),
        ]
    )
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(_collect_sans()), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=True,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fp = cert_fingerprint(cert)

    _atomic_write(key_path, key_pem, mode=0o600)
    _atomic_write(cert_path, cert_pem, mode=0o644)
    _atomic_write(fp_path, (fp + "\n").encode("utf-8"), mode=0o644)
    return cert_path, key_path, fp


def main() -> None:
    import argparse

    from factorix.platform.settings import get_settings

    parser = argparse.ArgumentParser(description="Ensure FactoriX TLS identity exists and print SHA-256 fingerprint.")
    parser.add_argument("--data-dir", default=None, help="Override FACTORIX_DATA_DIR")
    args = parser.parse_args()
    data_dir = args.data_dir or get_settings().data_dir
    _, _, fp = ensure_tls_identity(data_dir)
    print(fp)


if __name__ == "__main__":
    main()
