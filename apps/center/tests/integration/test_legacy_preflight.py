"""Read-only LEGACY preflight using private session copies of migrated PostgreSQL table shapes."""

import json
import os
from uuid import uuid4

import asyncpg
import pytest

from factorix.application.replication.legacy_preflight import inspect_catalog
from factorix.platform.db import to_asyncpg_dsn


@pytest.mark.asyncio
async def test_legacy_inventory_scopes_bindings_and_preserves_database_wide_downgrade_guard():
    conn = await asyncpg.connect(to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"]))
    tenant, other, origin, signal, model = (uuid4() for _ in range(5))
    try:
        # Never change another test's profile, mappings or peer state. LIKE copies
        # all column types and defaults but deliberately omits foreign keys.
        for table in ("tenants", "installation_profile", "peer_trust", "replica_identity_map",
                      "storage_bindings", "storage_objects"):
            await conn.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS)")
        await conn.execute(
            "INSERT INTO tenants(id,code,display_name,created_at) VALUES ($1,'tenant','Tenant',now())", tenant,
        )
        await conn.execute("""
            INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
            VALUES(1,gen_random_uuid(),'EDGE','Site')
        """)
        with pytest.raises(ValueError):
            await inspect_catalog(conn, tenant, pytest.fail)
        await conn.execute("UPDATE installation_profile SET role='CENTER'")
        with pytest.raises(ValueError):
            await inspect_catalog(conn, other, pytest.fail)
        empty = await inspect_catalog(conn, tenant, pytest.fail)
        assert empty["status"] == "NO_BLOCKER_FOUND" and not empty["schema_transport_pinned"]

        async def add(target, kind, column, mode=None, status="ACTIVE", scope=tenant, local=False):
            policy = {} if local else {"source_origin": "REPLICA", "origin_installation_id": str(origin)}
            if mode:
                policy["mode"] = mode
            policy["private_test_value"] = "ignored-metadata"
            key = f"sig:{target}" if kind == "signal" else f"mod:{target}:value"
            await conn.execute("""
                INSERT INTO storage_bindings(id,tenant_id,physical_db,physical_subtable,canonical_source_id,
                    source_kind,target_column,model_field_path,policy_config_json,status,signal_id)
                VALUES(gen_random_uuid(),$1,'private','series',$2,$3,$4,$5,$6::jsonb,$7,$8)
            """, scope, key, kind, column, "value" if kind == "model_field" else None,
                json.dumps(policy), status, target if local else None)

        for target, kind in ((signal, "signal"), (model, "model")):
            await conn.execute("""
                INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,
                    kind,origin_id,center_id)
                VALUES(gen_random_uuid(),$1,$2,$3,$4,gen_random_uuid(),$5)
            """, tenant, origin, other, kind, target)
        await conn.execute("""
            INSERT INTO storage_objects(id,tenant_id,object_type,physical_db,physical_name,recording_json)
            VALUES(gen_random_uuid(),$1,'subtable','private','series','{"mode":"INTERVAL"}')
        """, tenant)
        await add(signal, "signal", "change")
        await add(signal, "signal", "timed", "INTERVAL")
        await add(signal, "signal", "each", "EVERY_ACQUISITION", "PAUSED")
        await add(model, "model_field", "model")
        await add(uuid4(), "signal", "unknown", "FUTURE")
        await add(uuid4(), "signal", "local", local=True)
        await add(signal, "signal", "inactive", status="RETIRED")
        await add(signal, "signal", "other", scope=other)
        rows = []
        summary = await inspect_catalog(conn, tenant, rows.append)
        assert summary["status"] == "BLOCKED" and summary["binding_count"] == len(rows) == 5
        assert not summary["schema_transport_pinned"]
        assert "ignored-metadata" not in json.dumps(rows)
        assert {r["column"]: r["reasons"] for r in rows} == {
            "change": ["LEGACY_MISSES_QUALITY_CHANGES"],
            "timed": ["LEGACY_SKIPS_INTERVAL"],
            "each": ["LEGACY_SKIPS_EVERY_ACQUISITION"],
            "model": ["LEGACY_SKIPS_MODEL_FIELDS", "LEGACY_SKIPS_INTERVAL"],
            "unknown": ["REPLICA_OWNER_UNVERIFIED", "MODE_UNVERIFIED"],
        }
        assert await conn.fetchval("SELECT count(*) FROM storage_bindings") == 8

        # A pinned row in another tenant still blocks the existing migration.
        # Its identity must never appear in this tenant's report.
        await conn.execute("DELETE FROM storage_bindings WHERE tenant_id=$1", tenant)
        await conn.execute("""
            INSERT INTO peer_trust(id,tenant_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                                   peer_endpoint,peer_tls_fingerprint,credential_id,live_transport)
            VALUES(gen_random_uuid(),$1,'CENTER_TO_EDGE',gen_random_uuid(),gen_random_uuid(),'EDGE',
                   'https://peer.invalid','fixture',gen_random_uuid(),'WSS_V1')
        """, other)
        pinned = await inspect_catalog(conn, tenant, pytest.fail)
        assert pinned["status"] == "BLOCKED" and pinned["schema_transport_pinned"]
        assert pinned["binding_count"] == 0 and str(other) not in json.dumps(pinned)
        assert await conn.fetchval("SELECT live_transport FROM peer_trust") == "WSS_V1"
    finally:
        await conn.close()
