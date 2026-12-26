"""Bounded minute counters, never customer data or raw paths."""

from alembic import op

revision = "0039_integration_metrics"
down_revision = "0038_report_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE integration_metrics (
            tenant_id uuid REFERENCES tenants(id),
            installation_id uuid NOT NULL REFERENCES installation_profile(installation_id),
            bucket timestamptz NOT NULL,
            channel text NOT NULL CHECK (channel IN ('api','wss','webhook','mqtt')),
            category text NOT NULL CHECK (category IN ('latest','history','catalog','monitoring','other','session','frame','attempt')),
            succeeded bigint NOT NULL CHECK (succeeded>=0),
            failed bigint NOT NULL CHECK (failed>=0),
            retries bigint NOT NULL CHECK (retries>=0),
            bytes_sent bigint NOT NULL CHECK (bytes_sent>=0),
            histogram bigint[] NOT NULL CHECK (cardinality(histogram)=10),
            UNIQUE NULLS NOT DISTINCT (tenant_id,installation_id,bucket,channel,category)
        )
    """)
    op.execute("CREATE INDEX ix_integration_metrics_window ON integration_metrics(bucket)")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT FROM integration_metrics)
            THEN RAISE EXCEPTION 'Retain recorded operational metrics on application rollback.'; END IF;
        END $$
    """)
    op.drop_table("integration_metrics")
