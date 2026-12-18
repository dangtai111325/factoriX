"""Add the explicit Live transport mode to peer trust bindings.

``LEGACY`` keeps every existing binding on the current transport. ``WSS_V1`` marks a
binding that requires the certificate-pinned WSS Live path. Downgrade refuses to drop
the column while any binding still records a non-LEGACY transport so a rollback cannot
silently downgrade transport policy; a fresh/LEGACY-only round-trip succeeds.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0028_peer_live_transport"
down_revision = "0027_rbac_roles"
branch_labels = None
depends_on = None

_LIVE_TRANSPORTS = "'LEGACY', 'WSS_V1'"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE peer_trust ADD COLUMN IF NOT EXISTS live_transport TEXT NOT NULL DEFAULT 'LEGACY'"
    )
    op.execute("ALTER TABLE peer_trust DROP CONSTRAINT IF EXISTS peer_trust_live_transport_check")
    op.execute(
        "ALTER TABLE peer_trust ADD CONSTRAINT peer_trust_live_transport_check "
        f"CHECK (live_transport IN ({_LIVE_TRANSPORTS}))"
    )


def downgrade() -> None:
    bind = op.get_bind()
    column = bind.execute(
        text(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = ANY(current_schemas(false))
              AND table_name = 'peer_trust'
              AND column_name = 'live_transport'
            LIMIT 1
            """
        )
    ).scalar()
    if column is not None:
        pinned = int(
            bind.execute(
                text(
                    "SELECT COUNT(*) FROM peer_trust "
                    "WHERE live_transport IS DISTINCT FROM 'LEGACY'"
                )
            ).scalar()
            or 0
        )
        if pinned:
            raise RuntimeError(
                "Refusing downgrade 0028_peer_live_transport before dropping "
                "peer_trust.live_transport: "
                f"{pinned} peer_trust row(s) use WSS_V1 live transport. "
                "Set those bindings back to LEGACY first."
            )
    op.execute("ALTER TABLE peer_trust DROP CONSTRAINT IF EXISTS peer_trust_live_transport_check")
    op.execute("ALTER TABLE peer_trust DROP COLUMN IF EXISTS live_transport")
