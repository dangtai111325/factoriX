"""Only loopback and in-memory, ephemeral credentials. No PLC or file key required."""
from __future__ import annotations

import asyncio
from base64 import b64encode
from dataclasses import replace
from datetime import datetime, timezone
from ipaddress import ip_address
import json
from types import SimpleNamespace

import pytest
from asyncua import Server, ua
from asyncua.common.utils import ServiceError
from asyncua.crypto.cert_gen import generate_private_key, generate_self_signed_app_certificate
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, load_der_private_key
from cryptography.x509.oid import ExtendedKeyUsageOID

from factorix.application.collector.connections import bind_opc_profile
from factorix.domain.network import parse_allowlist
from factorix.modules.protocols import parse_config
from factorix.platform.errors import AppError
from factorix_acquisition.commissioning import Commissioner
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.opcua import from_config
from factorix_acquisition.driver_registry import _make_opcua
from factorix_core import opcua_profile as profile


def _pair(name: str, *, server: bool, days: int = 1, reuse: bytes | None = None) -> tuple[bytes, bytes]:
    key = load_der_private_key(reuse, password=None) if reuse else generate_private_key()
    cert = generate_self_signed_app_certificate(
        key, name, {}, [x509.UniformResourceIdentifier(f"urn:factory:{name}"),
                        x509.IPAddress(ip_address("127.0.0.1"))],
        [ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH], days=days,
    )
    return cert.public_bytes(Encoding.DER), key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())


def _credential(client, server):
    parts = {"client": client[0], "key": client[1], "server": server[0]}
    return profile.PREFIX + json.dumps({k: b64encode(v).decode("ascii") for k, v in parts.items()})


def test_bundle_is_never_config_and_no_mode_fallback():
    endpoint = "opc.tcp://127.0.0.1:4840"
    config = parse_config("opcua", {"endpoint": endpoint, "certificate": {"fake": True}})
    server = _pair("server", server=True)
    client = _pair("client", server=False)
    bundle = _credential(client, server)
    with pytest.raises(AppError):
        bind_opc_profile(config, {}, None)
    bind_opc_profile(config, {}, bundle)
    assert set(config["certificate"]) == {"server_sha256", "client_sha256", "expires"}
    assert b64encode(client[1]).decode() not in json.dumps(config)
    with pytest.raises(profile.ProfileError, match="does not match the endpoint"):
        profile.load_identity("opc.tcp://example.invalid:4840", bundle)
    with pytest.raises(profile.ProfileError, match="private key"):
        profile.load_identity(endpoint, _credential((client[0], server[1]), server))
    with pytest.raises(profile.ProfileError, match="expired"):
        profile.load_identity(endpoint, _credential(client, _pair("expired", server=True, days=0)))
    with pytest.raises(profile.ProfileError, match="usage"):
        profile.load_identity(endpoint, _credential(client, _pair("user", server=False)))
    for secret in (None, "wrong", profile.PREFIX + "unparseable", _credential(client, _pair("other", server=True))):
        with pytest.raises(ConnectorError) as exc:
            from_config(config, [], secret)
        assert exc.value.code == "SECURITY"
        assert "unparseable" not in str(exc.value)
    weaker = parse_config("opcua", {"endpoint": endpoint, "security_mode": "None", "allow_insecure": True})
    with pytest.raises(AppError):
        bind_opc_profile(weaker, config, None)
    with pytest.raises(ConnectorError, match="downgraded"):
        from_config(weaker, [], bundle)
    with pytest.raises(AppError):
        bind_opc_profile({**config, "endpoint": "opc.tcp://other.invalid:1234"}, config, None)
    edited = parse_config("opcua", config)
    bind_opc_profile(edited, config, None)
    assert edited == config


@pytest.mark.asyncio
async def test_encrypted_only_server_probe_subscription_rotation_and_reconnect(unused_tcp_port):
    endpoint = f"opc.tcp://127.0.0.1:{unused_tcp_port}/secure/"
    allow = parse_allowlist([f"127.0.0.1:{unused_tcp_port}"])
    server_pair = _pair("server", server=True)
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    await server.set_application_uri("urn:factory:server")
    await server.load_certificate(server_pair[0])
    await server.load_private_key(server_pair[1])
    server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
    client = _pair("client", server=False)
    bundle = _credential(client, server_pair)
    config = parse_config("opcua", {"endpoint": endpoint})
    bind_opc_profile(config, {}, bundle)

    async def secret(ref):
        assert ref == "fixture"
        return bundle

    host = SimpleNamespace(secret=secret, allowlist=allow, _baked_secrets={})
    job = {"secret_ref": "fixture"}
    spec = SimpleNamespace(config=config, connection=job, connection_id="test")
    index = await server.register_namespace("urn:fixture")
    node = await server.nodes.objects.add_variable(index, "Speed", 10.0)
    ids = [node.nodeid.to_string()]

    async with server:
        probe = await Commissioner._opc_connector(host, job, config, allow)
        try:
            assert (await probe.read_values(ids))[0]["value"] == 10.0
            assert probe.client.security_policy.Mode == ua.MessageSecurityMode.SignAndEncrypt
        finally:
            await probe.close()
        connector = await _make_opcua(host, spec)
        try:
            changed = asyncio.Event()
            sub, failed = await connector.subscribe(
                ids, lambda _, row: changed.set() if row["value"] == 90.0 else None, period_ms=50
            )
            assert not failed
            await node.write_value(90.0)
            await asyncio.wait_for(changed.wait(), 5)
            await connector.unsubscribe(sub)
            await connector.close()
            assert (await connector.read_values(ids))[0]["value"] == 90.0
            assert connector.generation == 2
            connector._identity = replace(connector._identity, expires=datetime.now(timezone.utc))
            with pytest.raises(ConnectorError, match="expired"):
                await connector.ensure_connected()
        finally:
            await connector.close()
        wrong_uri = _credential(client, server_pair)
        wrong = from_config(config, allow, wrong_uri)
        wrong._identity = replace(wrong._identity, server_uri="urn:factory:another-device")
        try:
            with pytest.raises(ConnectorError, match="application URI"):
                await wrong.ensure_connected()
            assert not wrong.connected
        finally:
            await wrong.close()
        bundle = _credential(_pair("rotated", server=False), server_pair)
        updated = parse_config("opcua", config)
        bind_opc_profile(updated, config, bundle)
        assert updated["certificate"]["client_sha256"] != config["certificate"]["client_sha256"]
        spec.config = updated
        rotated = await _make_opcua(host, spec)
        try:
            assert (await rotated.read_values(ids))[0]["value"] == 90.0
        finally:
            await rotated.close()


@pytest.mark.asyncio
async def test_both_sides_require_explicit_approval_of_exact_certificates(unused_tcp_port):
    """An unchanged URI or even public key must not silently enroll a replacement leaf."""
    endpoint = f"opc.tcp://127.0.0.1:{unused_tcp_port}/secure/"
    allow = parse_allowlist([f"127.0.0.1:{unused_tcp_port}"])
    server_pair = _pair("service", server=True)
    client = _pair("reader", server=False)
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    await server.set_application_uri("urn:factory:service")
    await server.load_certificate(server_pair[0])
    await server.load_private_key(server_pair[1])
    server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
    approved = set()
    decisions = []

    async def approve_client(certificate, application):
        allowed = certificate.public_bytes(Encoding.DER) in approved and application.ApplicationUri == "urn:factory:reader"
        decisions.append(allowed)
        if not allowed:
            raise ServiceError(ua.StatusCodes.BadCertificateUntrusted)

    server.set_certificate_validator(approve_client)
    index = await server.register_namespace("urn:fixture")
    node = await server.nodes.objects.add_variable(index, "Rate", 6.25)
    ids = [node.nodeid.to_string()]

    async def make_connector(*, runtime, local=client, peer=server_pair):
        bundle = _credential(local, peer)
        config = parse_config("opcua", {"endpoint": endpoint})
        bind_opc_profile(config, {}, bundle)

        async def secret(_ref):
            return bundle

        host = SimpleNamespace(secret=secret, allowlist=allow, _baked_secrets={})
        job = {"secret_ref": "fixture"}
        if runtime:
            spec = SimpleNamespace(config=config, connection=job, connection_id="fixture")
            return await _make_opcua(host, spec)
        return await Commissioner._opc_connector(host, job, config, allow)

    async def reject(connector, diagnostic):
        try:
            with pytest.raises(ConnectorError, match=diagnostic) as error:
                await connector.ensure_connected()
            assert error.value.code == "SECURITY"
            assert not connector.connected and connector.generation == 0
        finally:
            await connector.close()

    async def read(connector):
        try:
            assert (await connector.read_values(ids))[0]["value"] == 6.25
            assert connector.client.security_policy.Mode == ua.MessageSecurityMode.SignAndEncrypt
        finally:
            await connector.close()

    async with server:
        await reject(await make_connector(runtime=False), "BadCertificateUntrusted")
        await reject(await make_connector(runtime=True), "BadCertificateUntrusted")
        assert decisions == [False, False]
        approved.add(client[0])
        await read(await make_connector(runtime=False))
        await read(await make_connector(runtime=True))
        assert decisions[-2:] == [True, True]

        replacement = _pair("reader", server=False, reuse=client[1])
        await reject(await make_connector(runtime=True, local=replacement), "BadCertificateUntrusted")
        approved.clear()
        approved.add(replacement[0])
        await read(await make_connector(runtime=True, local=replacement))
        await reject(await make_connector(runtime=False), "BadCertificateUntrusted")
        stale_pin = _pair("service", server=True, reuse=server_pair[1])
        for runtime in (True, False):
            await reject(await make_connector(runtime=runtime, local=replacement, peer=stale_pin), "not trusted")
        await read(await make_connector(runtime=False, local=replacement))


@pytest.mark.asyncio
async def test_invalid_identity_failures_agree_before_probe_and_runtime():
    endpoint = "opc.tcp://127.0.0.1:4840"
    allow = parse_allowlist(["127.0.0.1:4840"])
    client = _pair("reader", server=False)
    server = _pair("service", server=True)
    valid = _credential(client, server)
    original = parse_config("opcua", {"endpoint": endpoint})
    bind_opc_profile(original, {}, valid)
    for change, bundle in (
        ({}, _credential(_pair("expired", server=False, days=0), server)),
        ({}, _credential(client, _pair("expired", server=True, days=0))),
        ({}, _credential(client, _pair("service", server=True))),
        ({"security_mode": "Sign"}, valid),
        ({"security_mode": "None", "security_policy": "None"}, valid),
        ({"security_policy": "Basic128Rsa15"}, valid),
        ({"allow_insecure": True}, valid),
        ({"anonymous": False}, valid),
        ({"username": "unsupported"}, valid),
    ):
        config = {**original, **change}

        async def secret(_ref):
            return bundle

        host = SimpleNamespace(secret=secret, allowlist=allow, _baked_secrets={})
        job = {"secret_ref": "fixture"}
        spec = SimpleNamespace(config=config, connection=job, connection_id="fixture")
        with pytest.raises(ConnectorError) as probe:
            await Commissioner._opc_connector(host, job, config, allow)
        with pytest.raises(ConnectorError) as runtime:
            await _make_opcua(host, spec)
        assert probe.value.code == runtime.value.code == "SECURITY"
        assert str(probe.value) == str(runtime.value)
        assert profile.PREFIX not in str(runtime.value)
