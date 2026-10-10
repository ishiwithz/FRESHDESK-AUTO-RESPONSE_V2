-- Step 2 of 3. Run as the PostgreSQL superuser, connected to the "kb" database:
--   psql -U postgres -d kb -v ON_ERROR_STOP=1 -f 02_extensions.sql
-- Creating "vector" needs superuser, and the pgvector files must already be installed
-- (see README.md). Safe to run again.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
