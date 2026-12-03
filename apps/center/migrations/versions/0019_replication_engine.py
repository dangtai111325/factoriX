"""Create sync policies, durable capture/outbox/inbox, checkpoints, backfill, gaps, and replica latest/history.

Revision ID: 0019_replication_engine
Revises: 0018_replica_catalog
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0019_replication_engine"
down_revision = "0018_replica_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_policies (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            fleet_installation_id UUID REFERENCES fleet_installations (id),
            origin_installation_id UUID NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
            scope_revision INTEGER NOT NULL DEFAULT 1,
            default_mode TEXT NOT NULL DEFAULT 'LATEST' CHECK (default_mode IN ('LOCAL_ONLY', 'LATEST', 'FULL_HISTORY')),
            rules_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            policy_hash TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, origin_installation_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_policy_status (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            desired_revision INTEGER NOT NULL DEFAULT 1,
            applied_revision INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'PENDING',
            diagnostics_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, origin_installation_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_outbox (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            peer_trust_id UUID NOT NULL REFERENCES peer_trust (id),
            stream_kind TEXT NOT NULL CHECK (stream_kind IN (
                'latest_signal', 'latest_model', 'signal_operational',
                'signal_recorded', 'model_snapshot', 'model_recorded'
            )),
            stream_generation UUID NOT NULL,
            seq BIGINT NOT NULL CHECK (seq > 0),
            source_kind TEXT NOT NULL,
            source_id UUID NOT NULL,
            source_epoch BIGINT NOT NULL DEFAULT 1,
            event_key TEXT NOT NULL,
            metadata_revision INTEGER NOT NULL DEFAULT 1,
            policy_revision INTEGER NOT NULL DEFAULT 1,
            payload_json JSONB NOT NULL,
            content_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN (
                'PREPARED', 'READY', 'IN_FLIGHT', 'RECEIPTED', 'ACKED',
                'REPAIR', 'GAP', 'QUARANTINED', 'FENCED'
            )),
            lease_owner TEXT,
            lease_token UUID,
            lease_until TIMESTAMPTZ,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TIMESTAMPTZ,
            receipt_at TIMESTAMPTZ,
            applied_at TIMESTAMPTZ,
            error_code TEXT,
            error_message TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, peer_trust_id, stream_kind, stream_generation, seq),
            UNIQUE (tenant_id, peer_trust_id, stream_kind, event_key)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_replication_outbox_pending
        ON replication_outbox (tenant_id, peer_trust_id, stream_kind, seq ASC)
        WHERE state IN ('READY', 'IN_FLIGHT', 'RECEIPTED')
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_inbox (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            stream_kind TEXT NOT NULL,
            stream_generation UUID NOT NULL,
            seq BIGINT NOT NULL CHECK (seq > 0),
            event_key TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            origin_source_id UUID NOT NULL,
            source_epoch BIGINT NOT NULL DEFAULT 1,
            metadata_revision INTEGER NOT NULL DEFAULT 1,
            policy_revision INTEGER NOT NULL DEFAULT 1,
            payload_json JSONB NOT NULL,
            content_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN (
                'RECEIVED', 'WAITING_METADATA', 'APPLYING', 'APPLIED',
                'QUARANTINED', 'FENCED', 'POLICY_EXCLUDED'
            )),
            lease_owner TEXT,
            lease_until TIMESTAMPTZ,
            reason_code TEXT,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            applied_at TIMESTAMPTZ,
            UNIQUE (tenant_id, origin_installation_id, stream_kind, stream_generation, seq),
            UNIQUE (tenant_id, origin_installation_id, stream_kind, event_key)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_replication_inbox_pending
        ON replication_inbox (tenant_id, origin_installation_id, stream_kind, seq ASC)
        WHERE state IN ('RECEIVED', 'WAITING_METADATA', 'APPLYING')
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_checkpoints (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            peer_installation_id UUID NOT NULL,
            stream_kind TEXT NOT NULL,
            stream_generation UUID NOT NULL,
            contiguous_received BIGINT NOT NULL DEFAULT 0,
            contiguous_applied BIGINT NOT NULL DEFAULT 0,
            next_send_seq BIGINT NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, peer_installation_id, stream_kind, stream_generation)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_backfill_jobs (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            fleet_installation_id UUID,
            origin_installation_id UUID NOT NULL,
            client_request_id TEXT NOT NULL,
            selector_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            history_mode TEXT NOT NULL DEFAULT 'signal_operational',
            from_ts TIMESTAMPTZ NOT NULL,
            to_ts TIMESTAMPTZ NOT NULL,
            high_water_seq BIGINT NOT NULL DEFAULT 0,
            cursor_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL CHECK (status IN (
                'QUEUED', 'RUNNING', 'PAUSED', 'COMPLETE', 'PARTIAL', 'CANCELED', 'FAILED'
            )),
            known_count BIGINT,
            produced_count BIGINT NOT NULL DEFAULT 0,
            applied_count BIGINT NOT NULL DEFAULT 0,
            coverage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            error_message TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, client_request_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replication_gap_ranges (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            mapped_source_id UUID,
            stream_kind TEXT NOT NULL,
            source_epoch BIGINT NOT NULL DEFAULT 1,
            from_ts TIMESTAMPTZ,
            to_ts TIMESTAMPTZ,
            from_seq BIGINT,
            to_seq BIGINT,
            reason TEXT NOT NULL,
            estimated_count BIGINT,
            resolution TEXT NOT NULL DEFAULT 'UNRESOLVED' CHECK (resolution IN (
                'UNRESOLVED', 'RECOVERED', 'PERMANENTLY_UNAVAILABLE'
            )),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_latest (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            mapped_source_id UUID NOT NULL,
            representation TEXT NOT NULL,
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            origin_epoch BIGINT NOT NULL DEFAULT 1,
            value_type TEXT NOT NULL,
            value_json JSONB NOT NULL DEFAULT 'null'::jsonb,
            unit TEXT,
            source_quality TEXT NOT NULL DEFAULT 'UNKNOWN',
            event_time TIMESTAMPTZ NOT NULL,
            source_time TIMESTAMPTZ,
            edge_received_time TIMESTAMPTZ,
            center_received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            center_applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            ordering_key TEXT NOT NULL DEFAULT '',
            source_evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, mapped_source_id, representation)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_source_capabilities (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            mapped_source_id UUID NOT NULL,
            policy_revision INTEGER NOT NULL DEFAULT 1,
            effective_mode TEXT NOT NULL DEFAULT 'LATEST',
            history_modes_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            fidelity TEXT NOT NULL DEFAULT 'latest_only',
            coverage_start TIMESTAMPTZ,
            coverage_end TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, mapped_source_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS replica_history_records (
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            mapped_source_id UUID NOT NULL,
            origin_installation_id UUID NOT NULL,
            origin_epoch BIGINT NOT NULL DEFAULT 1,
            stream_kind TEXT NOT NULL,
            event_key TEXT NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            source_time TIMESTAMPTZ,
            value_type TEXT NOT NULL,
            value_json JSONB NOT NULL DEFAULT 'null'::jsonb,
            unit TEXT,
            source_quality TEXT NOT NULL DEFAULT 'UNKNOWN',
            content_hash TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, mapped_source_id, stream_kind, event_key)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_replica_history_records_lookup ON replica_history_records (tenant_id, mapped_source_id, event_time DESC)"
    )


def downgrade() -> None:
    for tbl in (
        "replica_history_records",
        "replica_source_capabilities",
        "replica_latest",
        "replication_gap_ranges",
        "replication_backfill_jobs",
        "replication_checkpoints",
        "replication_inbox",
        "replication_outbox",
        "sync_policy_status",
        "sync_policies",
    ):
        op.execute(f"DROP TABLE IF EXISTS {tbl}")
