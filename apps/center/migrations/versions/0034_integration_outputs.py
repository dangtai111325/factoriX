"""Independent, scoped destinations and leased delivery attempts."""

from alembic import op

revision = "0034_integration_outputs"
down_revision = "0033_model_field_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE integration_outputs (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            installation_id uuid NOT NULL REFERENCES installation_profile(installation_id),
            name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 160),
            kind text NOT NULL CHECK (kind IN ('mqtt','webhook')),
            endpoint text NOT NULL,
            topic text,
            credential_ciphertext bytea,
            scope_json jsonb NOT NULL CHECK (jsonb_typeof(scope_json)='object'),
            point_ids uuid[] NOT NULL CHECK (cardinality(point_ids) BETWEEN 1 AND 50),
            trigger text NOT NULL CHECK (trigger IN ('change','periodic')),
            interval_ms integer NOT NULL CHECK (interval_ms BETWEEN 1000 AND 3600000),
            state text NOT NULL CHECK (state IN ('DRAFT','ACTIVE','PAUSED','REVOKED')),
            revision bigint NOT NULL DEFAULT 1,
            next_read_at timestamptz NOT NULL DEFAULT now(),
            last_fingerprint text,
            last_success_at timestamptz,
            last_error text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id,id)
        )
    """)
    op.execute("CREATE INDEX ix_integration_output_due ON integration_outputs(next_read_at) WHERE state='ACTIVE'")
    op.execute("CREATE INDEX ix_integration_output_scope ON integration_outputs(tenant_id,installation_id,created_at)")
    op.execute("""
        CREATE TABLE integration_deliveries (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            output_id uuid NOT NULL,
            revision bigint NOT NULL,
            event_id uuid NOT NULL,
            envelope bytea,
            test boolean NOT NULL DEFAULT false,
            replay boolean NOT NULL DEFAULT false,
            status text NOT NULL CHECK (status IN ('PENDING','SENDING','SUCCESS','FAILED','CANCELLED')),
            attempts integer NOT NULL DEFAULT 0,
            lease_id uuid,
            lease_until timestamptz,
            next_attempt_at timestamptz,
            last_error text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            UNIQUE (tenant_id,output_id,event_id),
            FOREIGN KEY (tenant_id,output_id) REFERENCES integration_outputs(tenant_id,id)
        )
    """)
    op.execute("CREATE INDEX ix_integration_delivery_due ON integration_deliveries(next_attempt_at) WHERE status='PENDING'")
    op.execute("CREATE INDEX ix_integration_delivery_lease ON integration_deliveries(lease_until) WHERE status='SENDING'")
    op.execute("CREATE INDEX ix_integration_delivery_owner ON integration_deliveries(tenant_id,output_id,created_at DESC,id)")
    op.execute("""
        CREATE TABLE integration_delivery_attempts (
            id uuid PRIMARY KEY,
            delivery_id uuid NOT NULL REFERENCES integration_deliveries(id) ON DELETE CASCADE,
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            status text NOT NULL CHECK (status IN ('SENDING','SUCCESS','RETRY','FAILED','CANCELLED')),
            reason text,
            http_status integer,
            payload_bytes integer NOT NULL
        )
    """)
    op.execute("CREATE INDEX ix_integration_attempts_delivery ON integration_delivery_attempts(delivery_id,started_at)")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM integration_outputs) OR EXISTS (SELECT FROM integration_deliveries)
            THEN RAISE EXCEPTION 'Retain delivery schema while outputs or delivery records exist.'; END IF;
        END $$
    """)
    op.drop_table("integration_delivery_attempts")
    op.drop_table("integration_deliveries")
    op.drop_table("integration_outputs")
