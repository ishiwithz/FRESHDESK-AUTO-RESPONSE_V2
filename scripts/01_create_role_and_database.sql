-- Step 1 of 3. Run as the PostgreSQL superuser, connected to the "postgres" database, with the
-- password for the "kb" role in the environment variable KB_PASSWORD (needs psql 15 or newer):
--   psql -U postgres -d postgres -v ON_ERROR_STOP=1 -f 01_create_role_and_database.sql
-- Creates the "kb" login role and the "kb" database. Safe to run again: it only creates what is
-- missing, and resets the role's password to KB_PASSWORD.
-- The password is read from the environment, so it is never on a command line and never in this
-- file. If KB_PASSWORD is not set, the statements below fail on the missing variable.

\getenv kb_password KB_PASSWORD

SELECT CASE
  WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kb')
    THEN format('ALTER ROLE kb PASSWORD %L', :'kb_password')
  ELSE format('CREATE ROLE kb LOGIN PASSWORD %L', :'kb_password')
END \gexec

SELECT 'CREATE DATABASE kb OWNER kb ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kb') \gexec
