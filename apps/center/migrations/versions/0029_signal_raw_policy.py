"""Add per-signal Raw operational history inherit policy to signal definitions.

``raw_inherit`` defaults to TRUE so every existing and new signal keeps the pre-upgrade
effective behavior: global operational recording policy AND raw_inherit. ``raw_policy_changed_at``
records the last explicit off/on policy change. Downgrade refuses to drop the columns while any
signal is still opted out (raw_inherit FALSE/NULL) so a rollback cannot silently re-enable Raw;
a fresh/inherit-only database round-trips cleanly.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0029_signal_raw_policy"
down_revision = "0028_peer_live_transport"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE signal_definitions "
        "ADD COLUMN IF NOT EXISTS raw_inherit BOOLEAN NOT NULL DEFAULT TRUE"
    )
    op.execute(
        "ALTER TABLE signal_definitions "
        "ADD COLUMN IF NOT EXISTS raw_policy_changed_at TIMESTAMPTZ"
    )


def downgrade() -> None:
    bind = op.get_bind()
    column = bind.execute(
        text(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = ANY(current_schemas(false))
              AND table_name = 'signal_definitions'
              AND column_name = 'raw_inherit'
            LIMIT 1
            """
        )
    ).scalar()
    if column is not None:
        pinned = int(
            bind.execute(
                text(
                    "SELECT COUNT(*) FROM signal_definitions "
                    "WHERE raw_inherit IS NOT TRUE"
                )
            ).scalar()
            or 0
        )
        if pinned:
            raise RuntimeError(
                "Refusing downgrade 0029_signal_raw_policy before dropping "
                "signal_definitions.raw_inherit: "
                f"{pinned} signal_definitions row(s) set raw_inherit FALSE/NULL. "
                "Set those signals back to raw_inherit TRUE first."
            )
    op.execute("ALTER TABLE signal_definitions DROP COLUMN IF EXISTS raw_policy_changed_at")
    op.execute("ALTER TABLE signal_definitions DROP COLUMN IF EXISTS raw_inherit")
