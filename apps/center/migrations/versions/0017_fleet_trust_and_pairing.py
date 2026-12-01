"""Create fleet_installations, peer_trust, pairing_sessions, and edge_mounts.

Revision ID: 0017_fleet_trust_and_pairing
Revises: 0016_installation_profile
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0017_fleet_trust_and_pairing"
down_revision = "0016_installation_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS fleet_installations (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            origin_installation_id UUID NOT NULL,
            origin_tenant_id UUID NOT NULL,
            label TEXT NOT NULL,
            peer_endpoint TEXT NOT NULL,
            tls_fingerprint TEXT NOT NULL,
            software_version TEXT NOT NULL DEFAULT '1.0',
            protocol_min INTEGER NOT NULL DEFAULT 1,
            protocol_max INTEGER NOT NULL DEFAULT 1,
            enrollment_state TEXT NOT NULL CHECK (enrollment_state IN ('PENDING', 'REGISTERED', 'CONFIRMED', 'REVOKED')),
            link_status TEXT NOT NULL DEFAULT 'PAIRING' CHECK (link_status IN ('UNPAIRED', 'PAIRING', 'ONLINE', 'OFFLINE', 'AUTH_ERROR', 'INCOMPATIBLE', 'REVOKED')),
            runtime_health TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (runtime_health IN ('UNKNOWN', 'HEALTHY', 'DEGRADED', 'UNHEALTHY')),
            sync_state TEXT NOT NULL DEFAULT 'INITIAL_SYNC' CHECK (sync_state IN ('IDLE', 'INITIAL_SYNC', 'CATCHING_UP', 'UP_TO_DATE', 'PAUSED', 'BLOCKED', 'DEGRADED')),
            desired_paused BOOLEAN NOT NULL DEFAULT FALSE,
            desired_policy_revision INTEGER NOT NULL DEFAULT 1,
            applied_policy_revision INTEGER NOT NULL DEFAULT 0,
            last_seen_at TIMESTAMPTZ,
            last_successful_sync_at TIMESTAMPTZ,
            health_summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at TIMESTAMPTZ,
            UNIQUE (tenant_id, origin_installation_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_fleet_installations_tenant_state ON fleet_installations (tenant_id, enrollment_state, link_status)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS peer_trust (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            fleet_installation_id UUID REFERENCES fleet_installations (id),
            direction TEXT NOT NULL CHECK (direction IN ('CENTER_TO_EDGE', 'EDGE_TO_CENTER')),
            peer_installation_id UUID NOT NULL,
            peer_tenant_id UUID NOT NULL,
            peer_role TEXT NOT NULL CHECK (peer_role IN ('EDGE', 'CENTER')),
            peer_label TEXT NOT NULL DEFAULT '',
            peer_endpoint TEXT NOT NULL,
            peer_tls_fingerprint TEXT NOT NULL,
            credential_id UUID NOT NULL UNIQUE,
            key_version INTEGER NOT NULL DEFAULT 1,
            token_hash TEXT,
            encrypted_token BYTEA,
            scopes_json JSONB NOT NULL DEFAULT '["replication"]'::jsonb,
            export_scope_json JSONB NOT NULL DEFAULT '{"mode":"ALL"}'::jsonb,
            sync_paused BOOLEAN NOT NULL DEFAULT FALSE,
            state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (state IN ('ACTIVE', 'ROTATING', 'REVOKED', 'DISCONNECTED')),
            expires_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            last_heartbeat_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_edge_single_active_center
        ON peer_trust ((1))
        WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING')
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_peer_trust_token_hash_active
        ON peer_trust (token_hash)
        WHERE token_hash IS NOT NULL AND state IN ('ACTIVE', 'ROTATING')
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pairing_sessions (
            request_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            direction TEXT NOT NULL CHECK (direction IN ('EDGE_INVITE', 'CENTER_INVITE', 'CENTER_PAIR_REQUEST')),
            code_hash TEXT NOT NULL,
            challenge_nonce TEXT NOT NULL,
            peer_installation_id UUID,
            peer_endpoint TEXT,
            peer_tls_fingerprint TEXT,
            intended_label TEXT,
            export_scope_json JSONB NOT NULL DEFAULT '{"mode":"ALL"}'::jsonb,
            content_hash TEXT,
            state TEXT NOT NULL CHECK (state IN ('OPEN', 'RESERVED', 'REGISTERED', 'CONFIRMED', 'EXPIRED', 'REVOKED', 'FAILED')),
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            error_code TEXT,
            error_message TEXT,
            expires_at TIMESTAMPTZ NOT NULL,
            reserved_at TIMESTAMPTZ,
            completed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pairing_sessions_tenant_state ON pairing_sessions (tenant_id, direction, state, expires_at DESC)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS edge_mounts (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants (id),
            fleet_installation_id UUID NOT NULL REFERENCES fleet_installations (id),
            origin_installation_id UUID NOT NULL,
            origin_root_id UUID,
            center_parent_id UUID REFERENCES resources (id),
            alias TEXT,
            scope_revision INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'UNBOUND' CHECK (status IN ('UNBOUND', 'ACTIVE', 'SCOPE_CONFLICT', 'DETACHED')),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, fleet_installation_id)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS edge_mounts")
    op.execute("DROP TABLE IF EXISTS pairing_sessions")
    op.execute("DROP TABLE IF EXISTS peer_trust")
    op.execute("DROP TABLE IF EXISTS fleet_installations")
