-- =====================================================================
-- 04_reader_role.sql : a user that can read the data but never change it
-- Used by Power BI. Only an admin can create users. In a Postgres you installed yourself, that is postgres:
--   psql -U postgres -h localhost -d riskdesk -f sql/04_reader_role.sql
-- Then choose its password. It is asked for, so it is never saved in a file:
--   psql -U postgres -h localhost -d riskdesk -c "\password riskdesk_reader"
-- In Docker the admin is riskdesk_user, and there is no user called postgres:
--   docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/04_reader_role.sql
--   docker compose exec db psql -U riskdesk_user -d riskdesk -c "\password riskdesk_reader"
-- Safe to re-run: it keeps the user and its password.
-- =====================================================================
\set ON_ERROR_STOP on
BEGIN;

-- Create the user only if it doesn't exist yet.
SELECT 'CREATE ROLE riskdesk_reader'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'riskdesk_reader')
\gexec

ALTER ROLE riskdesk_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;

-- Enter the database, look inside the schema, read the tables. Nothing else.
GRANT CONNECT ON DATABASE riskdesk TO riskdesk_reader;
GRANT USAGE   ON SCHEMA public     TO riskdesk_reader;
GRANT SELECT  ON ALL TABLES IN SCHEMA public TO riskdesk_reader;

-- The same for tables and views riskdesk_user creates later (Module 2 onwards).
ALTER DEFAULT PRIVILEGES FOR ROLE riskdesk_user IN SCHEMA public
    GRANT SELECT ON TABLES TO riskdesk_reader;

COMMIT;
