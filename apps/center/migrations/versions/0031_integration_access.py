"""Add opt-in external disclosure and credentials without changing existing grants."""

from alembic import op

revision = "0031_integration_access"
down_revision = "0030_outbox_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE integration_applications (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            installation_id uuid NOT NULL REFERENCES installation_profile(installation_id),
            name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 160),
            description text NOT NULL DEFAULT '' CHECK (length(description) <= 2000),
            enabled boolean NOT NULL,
            scope_revision bigint NOT NULL CHECK (scope_revision > 0),
            scope_json jsonb NOT NULL CHECK (jsonb_typeof(scope_json) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE INDEX ix_integration_apps_owner
            ON integration_applications (tenant_id, installation_id, created_at, id)
    """)
    op.execute("""
        CREATE TABLE integration_credentials (
            id uuid PRIMARY KEY,
            application_id uuid NOT NULL REFERENCES integration_applications(id),
            verifier text NOT NULL CHECK (length(verifier) = 64),
            issued_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL CHECK (expires_at > issued_at),
            revoked_at timestamptz,
            last_used_at timestamptz
        )
    """)
    op.execute("""
        CREATE INDEX ix_integration_keys_owner
            ON integration_credentials (application_id, issued_at DESC)
    """)
    op.execute("""
        CREATE TABLE replica_external_export_grants (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            peer_trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE,
            origin_installation_id uuid NOT NULL,
            origin_tenant_id uuid NOT NULL,
            origin_epoch bigint NOT NULL CHECK (origin_epoch > 0),
            source_kind text NOT NULL,
            source_id uuid NOT NULL,
            policy_revision bigint NOT NULL CHECK (policy_revision > 0),
            allow_external_export boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, peer_trust_id, origin_installation_id, origin_tenant_id,
                         origin_epoch, source_kind, source_id, policy_revision)
        )
    """)


def downgrade() -> None:
    # Never drop live application grants or key history to roll back a binary.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM integration_applications)
                OR EXISTS (SELECT FROM replica_external_export_grants) THEN
                RAISE EXCEPTION 'Integration access records exist. Retain schema and use a compatible release.';
            END IF;
        END $$
    """)
    op.drop_table("replica_external_export_grants")
    op.drop_table("integration_credentials")
    op.drop_table("integration_applications")
