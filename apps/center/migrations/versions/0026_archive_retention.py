"""Track the start of the archive window independently of normal edits."""

from alembic import op

revision = "0026_archive_retention"
down_revision = "0025_protocol_driver_framework"
branch_labels = None
depends_on = None

_TABLES = ("connections", "signal_definitions", "output_groups")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ")
        op.execute(f"UPDATE {table} SET archived_at = now() WHERE status = 'ARCHIVED' AND archived_at IS NULL")

    op.execute("""CREATE TABLE IF NOT EXISTS archive_retention_state (
        id SMALLINT PRIMARY KEY CHECK (id = 1), enabled_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("INSERT INTO archive_retention_state (id, enabled_at) VALUES (1, now()) ON CONFLICT (id) DO NOTHING")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS archive_retention_state")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS archived_at")
