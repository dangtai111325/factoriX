"""Introduce the fixed role catalog on admin accounts and allow multiple active users.

Legacy rows (and newly bootstrapped Administrators) default to ``ADMINISTRATOR``. The old
``one_active_admin`` unique index enforced a single active admin account; user administration
needs more than one active account, while the application keeps the last-active-Administrator
guard. Downgrade restores the legacy index only when the data still permits it so a fresh
upgrade/downgrade round-trip always succeeds.
"""

from __future__ import annotations

from alembic import op

revision = "0027_rbac_roles"
down_revision = "0026_archive_retention"
branch_labels = None
depends_on = None

_ROLES = "'ADMINISTRATOR', 'ENGINEER', 'OPERATOR', 'VIEWER', 'AUDITOR'"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE admin_accounts ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'ADMINISTRATOR'"
    )
    op.execute(
        "UPDATE admin_accounts SET role = 'ADMINISTRATOR' "
        f"WHERE role IS NULL OR role NOT IN ({_ROLES})"
    )
    op.execute("ALTER TABLE admin_accounts DROP CONSTRAINT IF EXISTS admin_accounts_role_check")
    op.execute(
        f"ALTER TABLE admin_accounts ADD CONSTRAINT admin_accounts_role_check CHECK (role IN ({_ROLES}))"
    )
    op.execute("DROP INDEX IF EXISTS one_active_admin")
    op.execute(
        "CREATE INDEX IF NOT EXISTS admin_accounts_tenant_role_idx "
        "ON admin_accounts (tenant_id, role) WHERE disabled_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS admin_accounts_tenant_role_idx")
    op.execute("ALTER TABLE admin_accounts DROP CONSTRAINT IF EXISTS admin_accounts_role_check")
    op.execute("ALTER TABLE admin_accounts DROP COLUMN IF EXISTS role")
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'one_active_admin') THEN
                IF (SELECT COUNT(*) FROM admin_accounts WHERE disabled_at IS NULL) <= 1 THEN
                    CREATE UNIQUE INDEX one_active_admin ON admin_accounts ((1)) WHERE disabled_at IS NULL;
                END IF;
            END IF;
        END $$;
        """
    )
