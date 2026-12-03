"""Keep applied ACK coverage after Edge outbox retention and telemetry resets."""

from alembic import op

revision = "0022_epoch_applied_coverage"
down_revision = "0021_durable_capture_intents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE replication_applied_coverage (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            peer_trust_id UUID NOT NULL REFERENCES peer_trust (id),
            source_epoch BIGINT NOT NULL,
            stream_kind TEXT NOT NULL,
            stream_generation UUID NOT NULL,
            acked_ranges INT8MULTIRANGE NOT NULL,
            PRIMARY KEY (tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation)
        )
    """)
    op.execute("""
        INSERT INTO replication_applied_coverage
            (tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation, acked_ranges)
        SELECT tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation,
            range_agg(int8range(seq, seq, '[]'))
        FROM replication_outbox
        WHERE state = 'ACKED' AND superseded_by_seq IS NULL
        GROUP BY tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation
    """)
    op.execute("""
        ALTER TABLE replication_gap_ranges
            ADD COLUMN peer_trust_id UUID REFERENCES peer_trust (id),
            ADD COLUMN stream_generation UUID
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE replication_gap_ranges DROP COLUMN stream_generation, DROP COLUMN peer_trust_id")
    op.execute("DROP TABLE replication_applied_coverage")
