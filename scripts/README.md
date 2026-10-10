# Fresh-database setup (PostgreSQL 18 on this machine)

These scripts create the knowledge-base database on the PostgreSQL installed on this machine:
the `kb` role, the `kb` database, the `vector` and `pgcrypto` extensions and every table of
migration 0001 (`docs/design.md` section 7). **No data is loaded** - the guide scan fills the
tables later. Docker's Postgres (port 5433) is only the throwaway database for tests; it is
not touched here.

## Prerequisites

1. **PostgreSQL 18** running as a Windows service on port 5432, with `psql.exe` at
   `C:\Program Files\PostgreSQL\18\bin\psql.exe` (pass `-PsqlPath` if it is elsewhere). You
   need the `postgres` superuser password; psql asks for it, the scripts never store it.
2. **pgvector 0.8.7** installed into that PostgreSQL. It is not part of the installer, so build
   it once (Visual Studio Build Tools with the C++ workload, and git):
   1. Open an **admin** "x64 Native Tools Command Prompt for VS 2022".
   2. Run:

      ```bat
      set "PGROOT=C:\Program Files\PostgreSQL\18"
      cd %TEMP%
      git clone --branch v0.8.7 https://github.com/pgvector/pgvector.git
      cd pgvector
      nmake /F Makefile.win
      nmake /F Makefile.win install
      ```

   3. No restart is needed. Check it: `SELECT * FROM pg_available_extensions WHERE name = 'vector';`
      returns one row.
3. `POSTGRES_PASSWORD` set in `.env` (letters and digits only). It becomes the password of the
   `kb` role, and `DATABASE_URL` in `.env` uses it (decision 39).

## What each file does

| File | Runs as | Database | Does |
| --- | --- | --- | --- |
| `01_create_role_and_database.sql` | superuser | `postgres` | Creates role `kb` (LOGIN) with the password read from the `KB_PASSWORD` environment variable (`\getenv`, psql 15+) - or resets its password if it exists - and creates database `kb` (owner `kb`, UTF8) if missing. |
| `02_extensions.sql` | superuser | `kb` | `CREATE EXTENSION IF NOT EXISTS vector;` and `pgcrypto`. |
| `03_schema.sql` | role `kb` | `kb` | All tables and indexes of migration 0001, empty; then creates `alembic_version` and stamps it `0001`. |
| `setup_database.ps1` | - | - | Runs the three in order. |

## Run it

From the repository root, in **Windows PowerShell or Windows Terminal** (not the PowerShell ISE,
which cannot show the hidden password prompt reliably):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_database.ps1
```

Parameters (all optional): `-PsqlPath`, `-DbHost localhost`, `-Port 5432`, `-SuperUser postgres`,
`-EnvFile <path to .env>`.

The script:

1. reads `POSTGRES_PASSWORD` from `.env` (same rules as python-dotenv: `export ` prefix, quotes,
   ` # comment` after an unquoted value, last duplicate wins) and stops if it is missing or empty;
2. asks **once** for the `postgres` superuser password at a hidden prompt (if you already set
   `$env:PGPASSWORD` in your session, it uses that and does not ask). The password is handed to
   psql through `PGPASSWORD` for each call only, never echoed, and your previous value is restored;
3. checks that pgvector is available and stops with the install steps above if it is not; stops
   with "already set up" if `public.kb_documents` already exists in `kb`, so a second run never
   touches your data;
4. runs `01`, `02`, `03` with `-v ON_ERROR_STOP=1`; the first error stops the run. The `kb`
   password goes to `01` through the `KB_PASSWORD` environment variable and to `03` through
   `PGPASSWORD`, so no password is ever on a command line. `03` runs with `--single-transaction`:
   if it fails, no table is created and you can simply run the script again;
5. prints the next steps.

Note: the `CREATE ROLE` / `ALTER ROLE` statement in `01` contains the password, so it can appear in
the PostgreSQL server log if `log_statement` is `ddl` or `all`. The default is `none`; check
`SHOW log_statement;` if the log is shared.

## Change the `kb` password later

As the superuser (for example in `psql -U postgres`):

```sql
ALTER ROLE kb PASSWORD 'NewPassword123';
```

Then set the same value as `POSTGRES_PASSWORD` in `.env` (letters and digits only). The same
statement text can reach the server log under the `log_statement` setting above.

## Verify

```powershell
$env:PGPASSWORD = "<POSTGRES_PASSWORD from .env>"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -h localhost -U kb -d kb -c "\dt" -c "SELECT * FROM alembic_version;" -c "SELECT count(*) FROM kb_documents;"
Remove-Item Env:PGPASSWORD
```

Expected: 9 tables plus `alembic_version`, version `0001`, and a count of 0. Then
`uv run python -m guide_ingestor scan` loads the guides.

## Later schema changes

`alembic_version` is already at `0001`, so future migrations apply with:

```powershell
uv run alembic upgrade head
```

Do not edit these SQL files for new changes; add an Alembic migration instead.
