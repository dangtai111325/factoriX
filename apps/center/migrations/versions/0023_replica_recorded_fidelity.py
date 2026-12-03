"""Keep recorded-fidelity metadata (quality reason, explicit null) on replicated history (EDGE-024)."""

from alembic import op

revision = "0023_replica_recorded_fidelity"
down_revision = "0022_epoch_applied_coverage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE replica_history_records
            ADD COLUMN quality_reason TEXT,
            ADD COLUMN is_null BOOLEAN
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE replica_history_records DROP COLUMN is_null, DROP COLUMN quality_reason")
