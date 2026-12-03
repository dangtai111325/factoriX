"""Journal external storage writes before they can become eligible for replication."""

from alembic import op

revision = "0021_durable_capture_intents"
down_revision = "0020_edge_review_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE replication_capture_intents (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            batch_id UUID NOT NULL,
            owner_id TEXT NOT NULL,
            owner_lock_key BIGINT,
            stream_kind TEXT NOT NULL CHECK (stream_kind IN (
                'signal_operational', 'signal_recorded', 'model_snapshot', 'model_recorded'
            )),
            source_kind TEXT NOT NULL,
            source_id UUID NOT NULL,
            resource_id UUID,
            source_epoch BIGINT NOT NULL DEFAULT 1,
            event_key TEXT NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            record_json JSONB NOT NULL,
            td_probe_json JSONB NOT NULL,
            state TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING', 'COMMITTED', 'ABORTED', 'GAPPED')),
            lease_until TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, stream_kind, event_key)
        )
    """)
    op.execute("""
        CREATE INDEX ix_replication_capture_intents_pending
        ON replication_capture_intents (state, lease_until)
        WHERE state = 'PENDING'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX ix_replication_capture_intents_pending")
    op.execute("DROP TABLE replication_capture_intents")
