"""The link reflects the last acknowledged heartbeat, independently of sync policy."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from factorix.application.fleet import service


@pytest.mark.asyncio
async def test_edge_heartbeat_expiry_and_recovery(monkeypatch):
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    profile = {"role": "EDGE", "installation_id": uuid4(), "display_name": "Plant"}
    trust = None

    async def get_profile(_session):
        return profile

    async def fetch_one(_session, query, _params):
        return trust if "FROM peer_trust" in query else None

    monkeypatch.setattr(service, "utcnow", lambda: now)
    monkeypatch.setattr(service, "get_profile", get_profile)
    monkeypatch.setattr(service, "fetch_one", fetch_one)
    monkeypatch.setattr(service, "_fingerprint_for_node", lambda _: "fingerprint")

    async def status():
        return await service.get_sync_status(None, tenant_id=profile["installation_id"])

    assert (await status())["link_status"] == "UNPAIRED"
    trust = {
        "peer_installation_id": uuid4(), "peer_endpoint": "https://center",
        "peer_tls_fingerprint": "fingerprint", "local_paused": True,
    }
    assert (await status())["link_status"] == "PAIRING"
    for age, expected in [(20, "ONLINE"), (20.001, "OFFLINE"), (0, "ONLINE")]:
        last = now - timedelta(seconds=age)
        trust["last_heartbeat_at"] = last
        result = await status()
        assert result["link_status"] == expected
        assert result["paired"] and result["effective_paused"]
        assert result["center"]["last_heartbeat_at"] == last
        assert service._effective_link_status({"link_status": "ONLINE", "last_seen_at": last}) == expected

    assert service._effective_link_status({"link_status": "REVOKED", "last_seen_at": now}) == "REVOKED"
