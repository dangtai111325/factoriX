"""Extend connection protocols and give each acquisition Job a name and source config."""

from alembic import op
import sqlalchemy as sa

revision = "0025_protocol_driver_framework"
down_revision = "0024_catalog_revision_allocator"
branch_labels = None
depends_on = None

_OLD = ("modbus_tcp", "opcua", "mqtt", "http", "websocket")
_NEW = ("siemens_s7", "mitsubishi_mc", "ethernet_ip", "omron_fins", "beckhoff_ads", "bacnet_ip", "sql_database")


def _replace_protocol_constraint(keys: tuple[str, ...]) -> None:
    values = ", ".join(f"'{key}'" for key in keys)
    op.execute("ALTER TABLE connections DROP CONSTRAINT IF EXISTS connections_protocol")
    op.execute(f"ALTER TABLE connections ADD CONSTRAINT connections_protocol CHECK (protocol IN ({values}))")


def upgrade() -> None:
    _replace_protocol_constraint(_OLD + _NEW)
    op.execute("ALTER TABLE acquisition_jobs ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT 'Default Job'")
    op.execute("ALTER TABLE acquisition_jobs ADD COLUMN IF NOT EXISTS source_config_json JSONB NOT NULL DEFAULT '{}'::jsonb")
    # Only upgraded databases can have unnamed siblings; fresh installs already have the index.
    op.execute("""
        WITH unnamed AS (
            SELECT id, row_number() OVER (PARTITION BY connection_id ORDER BY id) AS position
            FROM acquisition_jobs WHERE name = 'Default Job'
        )
        UPDATE acquisition_jobs AS j SET name = 'Job ' || j.id::text
        FROM unnamed WHERE j.id = unnamed.id AND unnamed.position > 1
    """)
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_acquisition_jobs_connection_name ON acquisition_jobs (connection_id, name)")


def downgrade() -> None:
    values = ", ".join(f"'{key}'" for key in _NEW)
    connection = op.get_bind()
    if connection.execute(sa.text(f"SELECT 1 FROM connections WHERE protocol IN ({values}) LIMIT 1")).scalar() is not None:
        raise RuntimeError("Cannot downgrade: connections still use protocol drivers introduced in revision 0025.")
    _replace_protocol_constraint(_OLD)
    op.execute("DROP INDEX IF EXISTS ux_acquisition_jobs_connection_name")
    op.execute("ALTER TABLE acquisition_jobs DROP COLUMN IF EXISTS source_config_json, DROP COLUMN IF EXISTS name")
