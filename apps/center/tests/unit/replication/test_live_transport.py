"""Local TLS fixtures exercise the actual WSS upgrade, never a demo endpoint."""

import ssl
from http import HTTPStatus

import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus

from factorix.application.installation.tls_identity import ensure_tls_identity
from factorix.application.replication.live_transport import LIVE_PATH, _verify_pin, connect_live_peer
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_pinned_tls_upgrade_bearer_and_pin_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    cert, key, fingerprint = ensure_tls_identity(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    upgrades = []

    async def handler(connection):
        upgrades.append((connection.request.path, connection.request.headers["Authorization"]))
        await connection.send("accepted")

    async with serve(handler, "127.0.0.1", 0, ssl=context) as server:
        endpoint = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        with pytest.raises(AppError) as mismatch:
            await connect_live_peer(endpoint, "0" * 64, "must-not-be-sent")
        assert mismatch.value.code == "TLS_FINGERPRINT_MISMATCH"
        assert not upgrades
        client = await connect_live_peer(endpoint, fingerprint, "fixture-token")
        try:
            assert await client.recv() == "accepted"
        finally:
            await client.close()
    assert upgrades == [(LIVE_PATH, "Bearer fixture-token")]


@pytest.mark.asyncio
async def test_live_transport_rejects_redirect_without_another_upgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    cert, key, fingerprint = ensure_tls_identity(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    paths = []

    async def redirect(connection, request):
        paths.append(request.path)
        response = connection.respond(HTTPStatus.TEMPORARY_REDIRECT, "redirect")
        response.headers["Location"] = "/should-not-be-called"
        return response

    async def handler(connection):
        pytest.fail("Redirect must not be followed")

    async with serve(handler, "127.0.0.1", 0, ssl=context, process_request=redirect) as server:
        endpoint = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        with pytest.raises((ValueError, InvalidStatus)):
            await connect_live_peer(endpoint, fingerprint, "fixture-token")
    assert paths == [LIVE_PATH]


def test_missing_actual_socket_certificate_fails_closed():
    with pytest.raises(AppError) as missing:
        _verify_pin(None, "a" * 64)
    assert missing.value.code == "TLS_FINGERPRINT_MISMATCH"
