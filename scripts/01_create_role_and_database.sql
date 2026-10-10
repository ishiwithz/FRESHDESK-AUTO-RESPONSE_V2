-- Step 1 of 3. Run as the PostgreSQL superuser, connected to the "postgres" database:
--   psql -U postgres -d postgres -v ON_ERROR_STOP=1 -v kb_password=... -f 01_create_role_and_database.sql
-- Creates the "kb" login role and the "kb" database. Safe to run again: it only
-- creates what is missing, and resets the role's password to :kb_password.
-- The password comes in as a psql variable; it is never written in this file.

SELECT CASE
  WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kb')
    THEN format('ALTER ROLE kb PASSWORD %L', :'kb_password')
  ELSE format('CREATE ROLE kb LOGIN PASSWORD %L', :'kb_password')
END \gexec

SELECT 'CREATE DATABASE kb OWNER kb ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kb') \gexec
