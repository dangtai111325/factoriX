-- Managed PostgreSQL least-privilege role provisioning (idempotent; re-runnable).
--
-- Roles:
--   * owner_role    : NOLOGIN role that owns the database/schema/objects created by migrations
--   * migrator_user : LOGIN used only by the separate migration one-shot; member of owner_role
--   * app_user      : runtime LOGIN with CONNECT + schema USAGE + DML/sequence rights only
--   * explorer_role : NOLOGIN read-only role granted to app_user/migrator_user for the explorer
--
-- Passwords are read from process environment by psql (\getenv), never from argv. The helper
-- infrastructure/docker/provision_managed_db.py populates these from direct env or *_FILE inputs.
\set ON_ERROR_STOP on

\set owner_role factorix_owner
\getenv owner_role POSTGRES_OWNER_ROLE
\set app_user factorix_app
\getenv app_user POSTGRES_APP_USER
\set app_password ''
\getenv app_password POSTGRES_APP_PASSWORD
\set migrator_user factorix_migrator
\getenv migrator_user POSTGRES_MIGRATOR_USER
\set migrator_password ''
\getenv migrator_password POSTGRES_MIGRATOR_PASSWORD
\set explorer_role factorix_explorer_ro
\getenv explorer_role POSTGRES_EXPLORER_ROLE
\set database ''
\getenv database POSTGRES_DB

SELECT COALESCE(NULLIF(:'owner_role', ''), 'factorix_owner') AS owner_role \gset
SELECT COALESCE(NULLIF(:'app_user', ''), 'factorix_app') AS app_user \gset
SELECT COALESCE(NULLIF(:'migrator_user', ''), 'factorix_migrator') AS migrator_user \gset
SELECT COALESCE(NULLIF(:'explorer_role', ''), 'factorix_explorer_ro') AS explorer_role \gset
SELECT COALESCE(NULLIF(:'database', ''), current_database()) AS database \gset

SELECT format('DO $do$ BEGIN RAISE EXCEPTION %L; END $do$', 'POSTGRES_APP_PASSWORD or POSTGRES_APP_PASSWORD_FILE is required')
WHERE :'app_password' = '' \gexec
SELECT format('DO $do$ BEGIN RAISE EXCEPTION %L; END $do$', 'POSTGRES_MIGRATOR_PASSWORD or POSTGRES_MIGRATOR_PASSWORD_FILE is required')
WHERE :'migrator_password' = '' \gexec
SELECT format('DO $do$ BEGIN RAISE EXCEPTION %L; END $do$', 'managed PostgreSQL role names must be distinct and must not reuse the bootstrap admin role')
WHERE :'owner_role' IN (:'app_user', :'migrator_user', :'explorer_role', current_user)
   OR :'app_user' IN (:'migrator_user', :'explorer_role', current_user)
   OR :'migrator_user' IN (:'explorer_role', current_user)
   OR :'explorer_role' = current_user \gexec

-- Owner role: NOLOGIN and no elevated attributes.
SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'owner_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'owner_role') \gexec
SELECT format('ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'owner_role') \gexec

-- Migrator LOGIN: only used by the separate migration one-shot; inherits owner_role.
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'migrator_user', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migrator_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'migrator_user', :'migrator_password') \gexec
GRANT :"owner_role" TO :"migrator_user" WITH INHERIT TRUE, SET TRUE;
ALTER ROLE :"migrator_user" SET role = :'owner_role';

-- Runtime application LOGIN: no ownership, no DDL, no elevated attributes.
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'app_user', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'app_user', :'app_password') \gexec

-- Dedicated read-only explorer role (table SELECT grants are managed by migration 0015/idempotent rerun).
SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'explorer_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'explorer_role') \gexec
SELECT format('ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'explorer_role') \gexec
GRANT :"explorer_role" TO :"app_user", :"migrator_user" WITH INHERIT FALSE, SET TRUE;

-- Ownership and least-privilege database/schema grants.
ALTER DATABASE :"database" OWNER TO :"owner_role";
ALTER SCHEMA public OWNER TO :"owner_role";
REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database" TO :"owner_role", :"migrator_user", :"app_user";
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO :"owner_role";
GRANT USAGE ON SCHEMA public TO :"migrator_user", :"app_user";
REVOKE CREATE ON SCHEMA public FROM :"app_user";

-- Fail-safe baseline: future owner-created tables are readable but not writable until the
-- post-migration maintenance matrix (003_managed_grants.sql) grants the minimal DML set.
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public GRANT SELECT ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";

-- The runtime application never mutates the migration ledger.
SELECT format('REVOKE ALL ON TABLE public.alembic_version FROM %I', :'app_user')
WHERE to_regclass('public.alembic_version') IS NOT NULL \gexec
SELECT format('GRANT SELECT ON TABLE public.alembic_version TO %I', :'app_user')
WHERE to_regclass('public.alembic_version') IS NOT NULL \gexec
