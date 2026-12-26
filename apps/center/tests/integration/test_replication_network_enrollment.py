"""PostgreSQL contract for time-limited one-time outbound pairing on a fresh synthetic Center."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from apps.center.tests.integration.conftest import assert_isolated_test_environment
from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant
from factorix.application.fleet import service
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_expired_and_reused_outbound_invites_cannot_create_or_rotate_trust(monkeypatch):
    assert_isolated_test_environment()
    async with _pg() as center:
        tenant = uuid4()
        await _seed_tenant(center, tenant)
        await center.execute(text("""
            INSERT INTO installation_profile (singleton_id, installation_id, role, display_name, tls_fingerprint)
            VALUES (1, :id, 'CENTER', 'Synthetic Enrollment Center', :fp)
            ON CONFLICT (singleton_id) DO UPDATE SET installation_id=EXCLUDED.installation_id,
                role=EXCLUDED.role, tls_fingerprint=EXCLUDED.tls_fingerprint
        """), {"id": uuid4(), "fp": "a" * 64})
        # Local setup may have bootstrapped its own tenant during migrations.
        owner = await service._tenant_id_of_node(center)
        actor, origin, origin_tenant = uuid4(), uuid4(), uuid4()
        body = {"origin_installation_id": str(origin), "origin_tenant_id": str(origin_tenant),
                "edge_endpoint": "https://synthetic-edge.test:8443", "edge_tls_fingerprint": "b" * 64,
                "label": "Synthetic Enrollment Edge"}
        expired = await service.create_pairing_code(center, tenant_id=owner, actor_id=actor)
        with monkeypatch.context() as clock:
            clock.setattr(service, "utcnow", lambda: expired["expires_at"] + timedelta(seconds=1))
            with pytest.raises(AppError) as error:
                await service.handle_outbound_register(center, dict(body, pairing_code=expired["pairing_code"]))
            assert error.value.code == "PAIRING_CODE_EXPIRED"
        counts = text("SELECT count(*) FROM peer_trust WHERE peer_installation_id=:origin")
        assert (await center.execute(counts, {"origin": origin})).scalar_one() == 0
        fresh = await service.create_pairing_code(center, tenant_id=owner, actor_id=actor)
        request = dict(body, pairing_code=fresh["pairing_code"])
        registered = await service.handle_outbound_register(center, request)
        assert str(registered["request_id"]) == fresh["request_id"]
        await center.commit()
        with pytest.raises(AppError) as error:
            await service.handle_outbound_register(center, request)
        assert error.value.code == "NO_ACTIVE_INVITE"
        row = (await center.execute(text("""
            SELECT f.id AS fleet, t.credential_id, t.state AS trust_state, t.key_version
            FROM fleet_installations f JOIN peer_trust t ON t.fleet_installation_id=f.id
            WHERE f.origin_installation_id=:origin
        """), {"origin": origin})).mappings().one()
        assert str(row["fleet"]) == str(registered["fleet_installation_id"])
        assert str(row["credential_id"]) == str(registered["credential_id"])
        assert row["trust_state"] == "ACTIVE" and row["key_version"] == 1
