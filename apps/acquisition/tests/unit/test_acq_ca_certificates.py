"""Tenant-scoped operator CA bundles, verified independently over local TLS."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import os
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

from factorix.domain.network import parse_allowlist
from factorix.platform.security import encrypt_secret
from factorix_acquisition.commissioning import Commissioner
from factorix_acquisition.config_provider import PgSecretStore
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.mqtt import MqttConnector
from factorix_acquisition.driver_registry import create_driver, resolve_ca
from factorix_acquisition.jobs import connection_fingerprint


def _certificates(tmp_path):
    ca = ec.generate_private_key(ec.SECP256R1())
    server = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Fixture CA")])
    now = datetime.now(timezone.utc)

    def make(key, subject, root):
        builder = (x509.CertificateBuilder().issuer_name(issuer).subject_name(subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
                   .add_extension(x509.BasicConstraints(ca=root, path_length=None), critical=True))
        if not root:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
        return builder.sign(ca, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    leaf = make(server, x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")]), False)
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    try:
        cert.write_bytes(leaf)
        key.write_bytes(server.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
    finally:
        cert.unlink(missing_ok=True)
        key.unlink(missing_ok=True)
    return make(ca, issuer, True).decode(), context


def _store(tenant, ref, contents):
    data_key = os.environ["FACTORIX_DATA_KEY"]
    encrypted = encrypt_secret(data_key, contents)

    async def fetch(sql, lookup, owner):
        assert "WHERE id = $1 AND tenant_id = $2" in sql
        if lookup == UUID(ref) and owner == UUID(tenant):
            return encrypted
        return None

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(fetchval=fetch)

    return PgSecretStore(data_key, SimpleNamespace(acquire=acquire))


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["mqtt", "sql_database"])
async def test_probe_and_runtime_use_same_managed_ca_in_loopback_tls(protocol, tmp_path, monkeypatch):
    tenant, ref = str(uuid4()), str(uuid4())
    pem, server_context = _certificates(tmp_path)
    store = _store(tenant, ref, pem)
    secret = AsyncMock(return_value="credential")
    monkeypatch.setattr(MqttConnector, "start", AsyncMock())

    async def echo(reader, writer):
        writer.write(b"ok")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(echo, "127.0.0.1", 0, ssl=server_context) as server:
        port = server.sockets[0].getsockname()[1]
        config = {"host": "127.0.0.1", "port": port, "ca_secret_ref": ref}
        if protocol == "mqtt":
            config.update(tls=True, tls_verify=True, anonymous=True)
        else:
            config.update(engine="postgresql", database="metrics", username="reader", tls_mode="verify_full")
        allowed = parse_allowlist([f"127.0.0.1:{port}"])
        runtime = SimpleNamespace(allowlist=allowed, allowlist_for=lambda *_: allowed, ca_certificate=store.get_ca,
                                  secret=secret, _baked_secrets={})
        job = {"protocol": protocol, "config_json": config, "tenant_id": tenant, "secret_ref": "login"}
        spec = SimpleNamespace(protocol=protocol, connection=job, connection_id="test", config=config, tenant_id=tenant)
        commissioner = Commissioner(AsyncMock(), runtime.allowlist_for, secret, store.get_ca)
        probe = (await commissioner._mqtt_connector(job, config, allowed, "test") if protocol == "mqtt"
                 else await commissioner._driver_for(job))
        driver = await create_driver(runtime, spec)
        try:
            for item in (driver, probe):
                ctx = item.client._ssl_context if protocol == "mqtt" else item._build_ssl_context()
                assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
                reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=ctx)
                try:
                    assert await reader.readexactly(2) == b"ok"
                finally:
                    writer.close()
                    await writer.wait_closed()
            assert pem not in str(job)
            if protocol == "sql_database":
                assert probe._credential == driver._credential == "credential"
            else:
                secret.assert_not_called()
        finally:
            await driver.close()
            await probe.close()


@pytest.mark.asyncio
async def test_unknown_or_cross_tenant_ca_never_uses_cached_login_or_system_roots(tmp_path):
    tenant, ref = str(uuid4()), str(uuid4())
    pem, _ = _certificates(tmp_path)
    store = _store(tenant, ref, pem)
    store._cache[ref] = ("stale", pem)
    for wrong_tenant, wrong_ref in ((str(uuid4()), ref), (tenant, str(uuid4())), (tenant, "not-managed")):
        with pytest.raises(ConnectorError) as exc:
            await store.get_ca(wrong_tenant, wrong_ref)
        assert exc.value.code == "CONFIG" and ref not in str(exc.value)
    assert await store.get_ca(tenant, ref) == pem


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["not-a-certificate", "-----BEGIN CERTIFICATE-----\ninvalid\n", "PRIVATE KEY"])
async def test_invalid_ca_reports_only_redacted_error(invalid):
    tenant, ref = str(uuid4()), str(uuid4())
    with pytest.raises(ConnectorError) as exc:
        await _store(tenant, ref, invalid).get_ca(tenant, ref)
    assert exc.value.code == "SECURITY"
    assert invalid not in str(exc.value) and ref not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol, config", [
    ("sql_database", {"tls_mode": "disable"}),
    ("mqtt", {"tls": False}),
    ("mqtt", {"tls": True, "tls_verify": False}),
])
async def test_ca_config_cannot_silently_disable_verification(protocol, config):
    lookup = AsyncMock()
    with pytest.raises(ConnectorError) as exc:
        await resolve_ca(protocol, {**config, "ca_secret_ref": "ca"}, "tenant", lookup)
    assert exc.value.code == "CONFIG"
    lookup.assert_not_called()


def test_ca_rotation_invalidates_transport():
    conn = {"protocol": "mqtt", "config_json": {"tls": True, "ca_secret_ref": str(uuid4())}, "ca_hash": "before"}
    assert connection_fingerprint(conn) != connection_fingerprint({**conn, "ca_hash": "after"})
