"""MQTT delivery policy and encrypted change-detection baseline."""

from alembic import op

revision = "0040_output_policy"
down_revision = "0039_integration_metrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE integration_outputs
            ADD COLUMN qos smallint,
            ADD COLUMN deadband double precision,
            ADD COLUMN last_baseline bytea
    """)
    op.execute("UPDATE integration_outputs SET qos=1 WHERE kind='mqtt'")
    op.execute("""
        ALTER TABLE integration_outputs
            ADD CONSTRAINT ck_integration_output_qos CHECK (
                (kind='webhook' AND qos IS NULL)
                OR (kind='mqtt' AND qos IS NOT NULL AND
                    (qos=1 OR (qos=0 AND trigger IN ('periodic','change'))))
            ),
            ADD CONSTRAINT ck_integration_output_deadband CHECK (
                deadband IS NULL OR (trigger='change' AND deadband>0 AND deadband<'Infinity'::double precision)
            ),
            ADD CONSTRAINT ck_integration_output_baseline CHECK (
                last_baseline IS NULL OR (deadband IS NOT NULL AND state='ACTIVE')
            )
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM integration_outputs WHERE qos=0 OR deadband IS NOT NULL)
            THEN RAISE EXCEPTION 'Refusing to discard configured MQTT or deadband policies.'; END IF;
        END $$
    """)
    op.execute("""
        ALTER TABLE integration_outputs DROP COLUMN last_baseline, DROP COLUMN deadband, DROP COLUMN qos
    """)
