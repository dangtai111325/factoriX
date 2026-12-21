"""Bound lease recovery and ACK polling independently of retained outbox history.

The general pending index interleaves READY, IN_FLIGHT and RECEIPTED. In a
large offline backlog, even a poll returning no rows could visit every page.
These partial indexes match the literal predicates used by delivery.py.
"""

from alembic import op

revision = "0030_outbox_dispatch"
down_revision = "0029_signal_raw_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX ix_replication_outbox_expiring
        ON replication_outbox (tenant_id, peer_trust_id, lease_until)
        WHERE state = 'IN_FLIGHT' AND lease_until IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX ix_replication_outbox_receipts
        ON replication_outbox (tenant_id, peer_trust_id, stream_kind, seq)
        WHERE state = 'RECEIPTED'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX ix_replication_outbox_receipts")
    op.execute("DROP INDEX ix_replication_outbox_expiring")
