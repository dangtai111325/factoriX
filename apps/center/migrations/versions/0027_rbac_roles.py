"""Introduce the fixed role catalog on admin accounts and allow multiple active users.

Legacy rows (and newly bootstrapped Administrators) default to ``ADMINISTRATOR``. The old
``one_active_admin`` unique index enforced a single active admin account; user administration
needs more than one active account, while the application keeps the last-active-Administrator
guard. Downgrade restores the legacy index only when the data still permits it so a fresh
upgrade/downgrade round-trip always succeeds.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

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
    bind = op.get_bind()
    role_column = bind.execute(
        text(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = ANY(current_schemas(false))
              AND table_name = 'admin_accounts'
              AND column_name = 'role'
            LIMIT 1
            """
        )
    ).scalar()
    if role_column is not None:
        active_total = int(
            bind.execute(
                text("SELECT COUNT(*) FROM admin_accounts WHERE disabled_at IS NULL")
            ).scalar()
            or 0
        )
        active_admins = int(
            bind.execute(
                text(
                    "SELECT COUNT(*) FROM admin_accounts "
                    "WHERE disabled_at IS NULL AND role = 'ADMINISTRATOR'"
                )
            ).scalar()
            or 0
        )
        if active_total != active_admins:
            raise RuntimeError(
                "Refusing downgrade 0027_rbac_roles before dropping admin_accounts.role: "
                f"{active_total - active_admins} active non-Administrator account(s) would gain "
                "legacy single-administrator semantics. Disable them first."
            )
        if active_admins > 1:
            raise RuntimeError(
                "Refusing downgrade 0027_rbac_roles before dropping admin_accounts.role: "
                f"{active_admins} active Administrator accounts exist, but legacy schema "
                "0026_archive_retention allows at most one active administrator. Disable the "
                "extra accounts first."
            )
    op.execute("DROP INDEX IF EXISTS admin_accounts_tenant_role_idx")
    op.execute("ALTER TABLE admin_accounts DROP CONSTRAINT IF EXISTS admin_accounts_role_check")
    op.execute("ALTER TABLE admin_accounts DROP COLUMN IF EXISTS role")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS one_active_admin "
        "ON admin_accounts ((1)) WHERE disabled_at IS NULL"
    )
