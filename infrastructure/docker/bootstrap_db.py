"""Create the application role inside the appliance. The password is not printed."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

_SHARED = Path(__file__).resolve().parents[2] / "apps" / "shared" / "src"
if _SHARED.is_dir() and str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))

from factorix_core.secret_files import resolve_secret  # noqa: E402

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def main() -> None:
    user = os.environ["POSTGRES_USER"]
    database = os.environ["POSTGRES_DB"]
    password = resolve_secret("POSTGRES_PASSWORD") or ""
    if not password:
        raise SystemExit("POSTGRES_PASSWORD or POSTGRES_PASSWORD_FILE is required.")
    if not _NAME.fullmatch(user) or not _NAME.fullmatch(database):
        raise SystemExit("POSTGRES_USER and POSTGRES_DB must be simple names.")
    quoted = password.replace("'", "''")
    role = f"""
    DO $$
    BEGIN
      IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{user}') THEN
        CREATE ROLE {user} LOGIN PASSWORD '{quoted}';
      ELSE
        ALTER ROLE {user} WITH LOGIN PASSWORD '{quoted}';
      END IF;
    END
    $$;
    """
    subprocess.run(["su", "postgres", "-c", "psql -d postgres -v ON_ERROR_STOP=1"], input=role, text=True, check=True)
    exists = subprocess.run(
        ["su", "postgres", "-c", "psql -d postgres -tAc \"SELECT 1 FROM pg_database WHERE datname = '%s'\"" % database],
        text=True,
        capture_output=True,
        check=True,
    )
    if exists.stdout.strip() != "1":
        subprocess.run(["su", "postgres", "-c", f"createdb -O {user} {database}"], check=True)


if __name__ == "__main__":
    main()
