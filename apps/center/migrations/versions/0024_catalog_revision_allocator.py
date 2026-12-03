"""Serialise catalog delta revisions per tenant so no change can share or skip a revision (EDGE-030)."""

from alembic import op

revision = "0024_catalog_revision_allocator"
down_revision = "0023_replica_recorded_fidelity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE replica_catalog_revision (
            tenant_id UUID PRIMARY KEY REFERENCES tenants (id),
            current_revision BIGINT NOT NULL DEFAULT 0,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    # Re-number the existing journal into a gapless 1..N sequence per tenant (several entities could
    # previously share one revision, which the sender's `revision > checkpoint` page then skipped).
    op.execute("""
        WITH ordered AS (
            SELECT seq, row_number() OVER (PARTITION BY tenant_id ORDER BY revision ASC, seq ASC) AS rn
            FROM replica_catalog_changes
        )
        UPDATE replica_catalog_changes c
        SET revision = o.rn
        FROM ordered o
        WHERE c.seq = o.seq AND c.revision <> o.rn
    """)
    op.execute("""
        INSERT INTO replica_catalog_revision (tenant_id, current_revision)
        SELECT tenant_id, COALESCE(MAX(revision), 0)
        FROM replica_catalog_changes
        GROUP BY tenant_id
    """)
    op.execute("""
        ALTER TABLE replica_catalog_changes
            ADD CONSTRAINT uq_replica_catalog_changes_tenant_rev UNIQUE (tenant_id, revision)
    """)


def downgrade() -> None:
    # The journal keeps its renumbered, gapless revisions; the pre-0024 duplicates are not restored.
    op.execute("ALTER TABLE replica_catalog_changes DROP CONSTRAINT IF EXISTS uq_replica_catalog_changes_tenant_rev")
    op.execute("DROP TABLE replica_catalog_revision")
