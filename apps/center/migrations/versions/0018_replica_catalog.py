"""Create replica catalog identity map, staging/change log, and normalized projection tables.

Revision ID: 0018_replica_catalog
Revises: 0017_fleet_trust_and_pairing
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0018_replica_catalog"
down_revision = "0017_fleet_trust_and_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_identity_map (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('resource_type', 'resource', 'relation', 'connection', 'signal', 'model', 'dashboard', 'storage')),
            origin_id UUID NOT NULL,
            center_id UUID NOT NULL,
            origin_revision INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id),
            UNIQUE (tenant_id, center_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_replica_identity_map_center ON replica_identity_map (tenant_id, center_id)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_catalog_state (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            scope_revision INTEGER NOT NULL DEFAULT 1,
            applied_revision INTEGER NOT NULL DEFAULT 0,
            high_water_seq BIGINT NOT NULL DEFAULT 0,
            manifest_checksum TEXT NOT NULL DEFAULT '',
            last_snapshot_id UUID,
            last_applied_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, origin_installation_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_catalog_staging (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            snapshot_id UUID NOT NULL,
            chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
            chunk_count INTEGER NOT NULL CHECK (chunk_count > 0),
            chunk_hash TEXT NOT NULL,
            manifest_json JSONB NOT NULL,
            payload_json JSONB NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, origin_installation_id, snapshot_id, chunk_index)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_catalog_changes (
            seq BIGSERIAL PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            revision BIGINT NOT NULL,
            entity_kind TEXT NOT NULL,
            entity_id UUID NOT NULL,
            operation TEXT NOT NULL CHECK (operation IN ('UPSERT', 'TOMBSTONE')),
            payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            payload_hash TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, revision, entity_kind, entity_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_replica_catalog_changes_rev ON replica_catalog_changes (tenant_id, revision ASC)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_origin_epochs (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            current_epoch BIGINT NOT NULL DEFAULT 1 CHECK (current_epoch >= 1),
            cutoff_at TIMESTAMPTZ,
            transition_reason TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, origin_installation_id, origin_tenant_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_types (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            key TEXT NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            schema_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            revision INTEGER NOT NULL DEFAULT 1,
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_resources (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            mapped_parent_id UUID,
            mapped_type_id UUID,
            type_key TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            revision INTEGER NOT NULL DEFAULT 1,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_replica_resources_origin_parent ON replica_resources (tenant_id, origin_installation_id, mapped_parent_id)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_relations (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            mapped_from_id UUID NOT NULL,
            mapped_to_id UUID NOT NULL,
            relation_code TEXT NOT NULL,
            valid_from TIMESTAMPTZ,
            valid_to TIMESTAMPTZ,
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_connections (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            name TEXT NOT NULL,
            protocol TEXT NOT NULL,
            status TEXT NOT NULL,
            health TEXT NOT NULL DEFAULT 'UNKNOWN',
            last_success_at TIMESTAMPTZ,
            version INTEGER NOT NULL DEFAULT 1,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_signals (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            mapped_resource_id UUID NOT NULL,
            key TEXT NOT NULL,
            display_name TEXT NOT NULL,
            data_type TEXT NOT NULL,
            unit TEXT,
            expected_interval_ms INTEGER,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            version INTEGER NOT NULL DEFAULT 1,
            history_capable BOOLEAN NOT NULL DEFAULT TRUE,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_replica_signals_res ON replica_signals (tenant_id, mapped_resource_id)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_models (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            mapped_resource_id UUID,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            schema_version INTEGER NOT NULL DEFAULT 1,
            fields_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            safe_spec_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            revision INTEGER NOT NULL DEFAULT 1,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_dashboards (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            published_revision INTEGER NOT NULL DEFAULT 1,
            document_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            assets_manifest_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_storage_inventory (
            center_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_id UUID NOT NULL,
            kind TEXT NOT NULL,
            logical_name TEXT NOT NULL,
            schema_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            retention_days INTEGER,
            size_bytes BIGINT,
            recorded_sources_count INTEGER NOT NULL DEFAULT 0,
            sampled_at TIMESTAMPTZ,
            accessible BOOLEAN NOT NULL DEFAULT TRUE,
            UNIQUE (tenant_id, origin_installation_id, origin_id)
        )
        """
    )


def downgrade() -> None:
    for tbl in (
        "replica_storage_inventory",
        "replica_dashboards",
        "replica_models",
        "replica_signals",
        "replica_connections",
        "replica_relations",
        "replica_resources",
        "replica_types",
        "replica_origin_epochs",
        "replica_catalog_changes",
        "replica_catalog_staging",
        "replica_catalog_state",
        "replica_identity_map",
    ):
        op.execute(f"DROP TABLE IF EXISTS {tbl}")
