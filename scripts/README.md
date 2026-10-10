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
| `01_create_role_and_database.sql` | superuser | `postgres` | Creates role `kb` (LOGIN) with the password from the psql variable `kb_password` - or resets its password if it exists - and creates database `kb` (owner `kb`, UTF8) if missing. |
| `02_extensions.sql` | superuser | `kb` | `CREATE EXTENSION IF NOT EXISTS vector;` and `pgcrypto`. |
| `03_schema.sql` | role `kb` | `kb` | All tables and indexes of migration 0001, empty; then creates `alembic_version` and stamps it `0001`. |
| `setup_database.ps1` | - | - | Runs the three in order. |

## Run it

From the repository root, in Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_database.ps1
```

Parameters (all optional): `-PsqlPath`, `-DbHost localhost`, `-Port 5432`, `-SuperUser postgres`,
`-EnvFile <path to .env>`.

The script:

1. reads `POSTGRES_PASSWORD` from `.env` and stops if it is empty;
2. asks psql (you type the `postgres` password) whether pgvector is available and stops with the
   install steps above if it is not; stops with "already set up" if `public.kb_documents` already
   exists in `kb`, so a second run never touches your data;
3. runs `01`, `02`, `03` with `-v ON_ERROR_STOP=1`; the first error stops the run. Each superuser
   call prompts for the password; to type it once, set `$env:PGPASSWORD` in your own PowerShell
   session first (the script restores your value afterwards and uses the `kb` password only for `03`);
4. prints the next steps.

If `03` fails half-way, drop the database (`DROP DATABASE kb;` as superuser) and run the script again.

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
