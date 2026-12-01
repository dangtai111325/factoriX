"""Create singleton installation_profile and drop retired legacy edge tables.

Revision ID: 0016_installation_profile
Revises: 0015_explorer_ro_role
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_installation_profile"
down_revision = "0015_explorer_ro_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS installation_profile (
            singleton_id INTEGER PRIMARY KEY DEFAULT 1 CHECK (singleton_id = 1),
            installation_id UUID NOT NULL UNIQUE,
            role TEXT NOT NULL CHECK (role IN ('EDGE', 'CENTER')),
            display_name TEXT NOT NULL,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            advertised_endpoint TEXT,
            tls_fingerprint TEXT,
            schema_version INTEGER NOT NULL DEFAULT 1,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            idempotency_key TEXT,
            setup_payload_hash TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            initialized_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )

    # Backfill existing initialized upgrades cleanly as EDGE once; keep fresh empty DBs uninitialized.
    op.execute(
        """
        INSERT INTO installation_profile (
            singleton_id,
            installation_id,
            role,
            display_name,
            timezone,
            schema_version,
            version,
            created_at,
            initialized_at,
            updated_at
        )
        SELECT
            1,
            gen_random_uuid(),
            'EDGE',
            COALESCE(
                NULLIF(BTRIM((SELECT t.display_name FROM tenants t ORDER BY t.created_at ASC NULLS LAST LIMIT 1)), ''),
                'FactoriX Edge'
            ),
            COALESCE(
                NULLIF(BTRIM((SELECT a.timezone FROM admin_accounts a WHERE a.disabled_at IS NULL ORDER BY a.created_at ASC NULLS LAST LIMIT 1)), ''),
                'UTC'
            ),
            1,
            1,
            now(),
            now(),
            now()
        WHERE EXISTS (SELECT 1 FROM admin_accounts WHERE disabled_at IS NULL)
          AND NOT EXISTS (SELECT 1 FROM installation_profile)
        ON CONFLICT (singleton_id) DO NOTHING
        """
    )

    # Drop legacy fleet/deployment/enrollment tables after Phase 0 removed runtime callers.
    # Retain connections.edge_id nullable without FK for historical provenance only.
    op.execute("ALTER TABLE connections DROP CONSTRAINT IF EXISTS connections_edge_id_fkey")
    op.execute("DROP TABLE IF EXISTS edge_enrollment_tokens")
    op.execute("DROP TABLE IF EXISTS deployment_events")
    op.execute("DROP TABLE IF EXISTS configuration_releases")
    op.execute("DROP TABLE IF EXISTS configuration_drafts")
    op.execute("DROP TABLE IF EXISTS edge_nodes")


def downgrade() -> None:
    op.drop_table("installation_profile")
