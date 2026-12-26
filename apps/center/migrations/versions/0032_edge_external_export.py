"""Persist explicit Edge owner decisions and fence their Center projections."""
from alembic import op

revision = "0032_edge_external_export"
down_revision = "0031_integration_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE edge_external_export_grants (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            peer_trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE,
            origin_installation_id uuid NOT NULL,
            peer_installation_id uuid NOT NULL,
            peer_key_version integer NOT NULL CHECK (peer_key_version > 0),
            origin_epoch bigint NOT NULL CHECK (origin_epoch > 0),
            policy_revision bigint NOT NULL CHECK (policy_revision > 0),
            scope_revision bigint NOT NULL CHECK (scope_revision > 0),
            source_kind text NOT NULL CHECK (source_kind IN ('signal','asset')),
            source_id uuid NOT NULL,
            signal_id uuid GENERATED ALWAYS AS (CASE WHEN source_kind='signal' THEN source_id END)
                STORED REFERENCES signal_definitions(id) ON DELETE CASCADE,
            asset_id uuid GENERATED ALWAYS AS (CASE WHEN source_kind='asset' THEN source_id END)
                STORED REFERENCES resources(id) ON DELETE CASCADE,
            catalog_revision bigint NOT NULL CHECK (catalog_revision > 0),
            PRIMARY KEY (tenant_id, peer_trust_id, source_kind, source_id)
        )
    """)
    # Existing projections have no authenticated key generation and are ineligible until a new snapshot.
    op.execute("ALTER TABLE replica_external_export_grants ADD COLUMN peer_key_version integer")
    op.execute("ALTER TABLE replica_catalog_state ADD COLUMN external_export_snapshot_revision bigint")
    op.execute("ALTER TABLE replica_catalog_state ADD COLUMN external_export_snapshot_digest text")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM edge_external_export_grants)
                OR EXISTS (SELECT FROM replica_external_export_grants WHERE peer_key_version IS NOT NULL)
            THEN RAISE EXCEPTION 'Retain the external export schema while owner decisions exist.'; END IF;
        END $$
    """)
    op.execute("ALTER TABLE replica_catalog_state DROP COLUMN external_export_snapshot_digest")
    op.execute("ALTER TABLE replica_catalog_state DROP COLUMN external_export_snapshot_revision")
    op.execute("ALTER TABLE replica_external_export_grants DROP COLUMN peer_key_version")
    op.drop_table("edge_external_export_grants")
