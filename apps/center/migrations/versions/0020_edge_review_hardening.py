"""Harden replication, single-leader, 3-state pause, health, rotation, and backfill cursor.

Revision ID: 0020_edge_review_hardening
Revises: 0019_replication_engine
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0020_edge_review_hardening"
down_revision = "0019_replication_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # peer_trust: 3-state pause (EDGE-016), O(1) outbox byte counter (EDGE-020),
    # catalog push tracking (EDGE-011), and stateful credential rotation (EDGE-023).
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS local_paused BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS center_paused BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS security_suspended BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("UPDATE peer_trust SET local_paused = sync_paused WHERE direction = 'EDGE_TO_CENTER'")
    op.execute("UPDATE peer_trust SET center_paused = sync_paused WHERE direction = 'CENTER_TO_EDGE'")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS pending_outbox_bytes BIGINT NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS last_pushed_catalog_rev BIGINT NOT NULL DEFAULT 0")
    op.execute(
        "ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS rotation_state TEXT NOT NULL DEFAULT 'IDLE' "
        "CHECK (rotation_state IN ('IDLE', 'PENDING_DELIVERY', 'DELIVERED', 'CONFIRMED', 'FAILED'))"
    )
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS pending_encrypted_token BYTEA")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS pending_credential_id UUID")
    op.execute("ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS pending_key_version INTEGER")

    # replication_outbox: fast byte accounting, resource/field_path for policy revalidation, latest coalescing.
    op.execute("ALTER TABLE replication_outbox ADD COLUMN IF NOT EXISTS payload_bytes INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE replication_outbox ADD COLUMN IF NOT EXISTS resource_id UUID")
    op.execute("ALTER TABLE replication_outbox ADD COLUMN IF NOT EXISTS field_path TEXT")
    op.execute("ALTER TABLE replication_outbox ADD COLUMN IF NOT EXISTS superseded_by_seq BIGINT")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_replication_outbox_latest_source
        ON replication_outbox (tenant_id, peer_trust_id, stream_kind, source_id, seq DESC)
        WHERE state IN ('READY', 'IN_FLIGHT')
        """
    )

    # replication_inbox: strict TDengine confirmation (EDGE-003) & anti-HOL retry scheduling (EDGE-021).
    op.execute("ALTER TABLE replication_inbox ADD COLUMN IF NOT EXISTS td_applied BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE replication_inbox ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ")
    op.execute("ALTER TABLE replication_inbox ADD COLUMN IF NOT EXISTS wait_attempts INTEGER NOT NULL DEFAULT 0")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_replication_inbox_received_fair
        ON replication_inbox (origin_installation_id, received_at ASC, seq ASC)
        WHERE state = 'RECEIVED'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_replication_inbox_waiting_retry
        ON replication_inbox (retry_after ASC NULLS FIRST, received_at ASC)
        WHERE state = 'WAITING_METADATA'
        """
    )

    # replication_checkpoints: O(1) sparse range watermarks (EDGE-019).
    op.execute("ALTER TABLE replication_checkpoints ADD COLUMN IF NOT EXISTS received_ranges_json JSONB NOT NULL DEFAULT '[]'::jsonb")
    op.execute("ALTER TABLE replication_checkpoints ADD COLUMN IF NOT EXISTS applied_ranges_json JSONB NOT NULL DEFAULT '[]'::jsonb")

    # replica_source_capabilities: accurate coverage tracking (EDGE-010).
    op.execute("ALTER TABLE replica_source_capabilities ADD COLUMN IF NOT EXISTS edge_retained_from TIMESTAMPTZ")
    op.execute("ALTER TABLE replica_source_capabilities ADD COLUMN IF NOT EXISTS edge_retained_to TIMESTAMPTZ")
    op.execute("ALTER TABLE replica_source_capabilities ADD COLUMN IF NOT EXISTS replicated_from TIMESTAMPTZ")
    op.execute("ALTER TABLE replica_source_capabilities ADD COLUMN IF NOT EXISTS replicated_to TIMESTAMPTZ")
    op.execute("ALTER TABLE replica_source_capabilities ADD COLUMN IF NOT EXISTS policy_excluded BOOLEAN NOT NULL DEFAULT FALSE")

    # replica_storage_inventory: ensure bindings_json column exists (EDGE-014).
    op.execute("ALTER TABLE replica_storage_inventory ADD COLUMN IF NOT EXISTS bindings_json JSONB NOT NULL DEFAULT '[]'::jsonb")

    # Durable Edge -> Center epoch transitions outbox (EDGE-008).
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_epoch_transitions (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            previous_epoch BIGINT NOT NULL,
            new_epoch BIGINT NOT NULL,
            cutoff_at TIMESTAMPTZ NOT NULL,
            reason TEXT NOT NULL DEFAULT 'TELEMETRY_RESET',
            state TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING', 'DELIVERED')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            delivered_at TIMESTAMPTZ
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS replication_epoch_transitions")
    op.execute("ALTER TABLE replica_storage_inventory DROP COLUMN IF EXISTS bindings_json")
    op.execute("DROP INDEX IF EXISTS ix_replication_inbox_waiting_retry")
    op.execute("DROP INDEX IF EXISTS ix_replication_inbox_received_fair")
    op.execute("DROP INDEX IF EXISTS ix_replication_outbox_latest_source")
    for col in ("edge_retained_from", "edge_retained_to", "replicated_from", "replicated_to", "policy_excluded"):
        op.execute(f"ALTER TABLE replica_source_capabilities DROP COLUMN IF EXISTS {col}")
    for col in ("received_ranges_json", "applied_ranges_json"):
        op.execute(f"ALTER TABLE replication_checkpoints DROP COLUMN IF EXISTS {col}")
    for col in ("td_applied", "retry_after", "wait_attempts"):
        op.execute(f"ALTER TABLE replication_inbox DROP COLUMN IF EXISTS {col}")
    for col in ("payload_bytes", "resource_id", "field_path", "superseded_by_seq"):
        op.execute(f"ALTER TABLE replication_outbox DROP COLUMN IF EXISTS {col}")
    for col in (
        "local_paused",
        "center_paused",
        "security_suspended",
        "pending_outbox_bytes",
        "last_pushed_catalog_rev",
        "rotation_state",
        "pending_encrypted_token",
        "pending_credential_id",
        "pending_key_version",
    ):
        op.execute(f"ALTER TABLE peer_trust DROP COLUMN IF EXISTS {col}")
