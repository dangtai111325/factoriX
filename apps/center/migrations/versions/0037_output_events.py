"""Explicit owner-only event outputs with stable alarm sequence ordering."""

from alembic import op

revision = "0037_output_events"
down_revision = "0036_alarm_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE integration_outputs
            DROP CONSTRAINT integration_outputs_trigger_check,
            DROP CONSTRAINT integration_outputs_point_ids_check,
            ADD CONSTRAINT integration_outputs_trigger_check CHECK (trigger IN ('periodic','change','alarm','report')),
            ADD CONSTRAINT integration_outputs_point_ids_check CHECK (
                (trigger IN ('alarm','report') AND cardinality(point_ids)=0)
                OR (trigger IN ('periodic','change') AND cardinality(point_ids) BETWEEN 1 AND 50)
            )
    """)
    op.execute("ALTER TABLE integration_deliveries ADD COLUMN event_sequence bigint CHECK (event_sequence>0)")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM integration_outputs WHERE trigger IN ('alarm','report'))
            THEN RAISE EXCEPTION 'Retain event delivery schema while event outputs exist.'; END IF;
        END $$
    """)
    op.execute("ALTER TABLE integration_deliveries DROP COLUMN event_sequence")
    op.execute("""
        ALTER TABLE integration_outputs
            DROP CONSTRAINT integration_outputs_trigger_check,
            DROP CONSTRAINT integration_outputs_point_ids_check,
            ADD CONSTRAINT integration_outputs_trigger_check CHECK (trigger IN ('periodic','change')),
            ADD CONSTRAINT integration_outputs_point_ids_check CHECK (cardinality(point_ids) BETWEEN 1 AND 50)
    """)
