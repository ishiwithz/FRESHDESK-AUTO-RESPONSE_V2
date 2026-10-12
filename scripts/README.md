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

Expected: 9 tables plus `alembic_version`, version `0001`, and a count of 0. Then load the guides
(next section).

## First load

The guide scan fills the empty database from `data/user-guides` once; later scans only pick up
new, changed and removed files.

1. **Set the AI keys in `.env`.** `OPENAI_API_KEY`, `VISION_MODEL` (a model that accepts images)
   and `EMBEDDING_MODEL` (with `EMBEDDING_DIMENSIONS=1024`). Keep `DATABASE_URL` on
   `localhost:5432` as above.
2. **Run the scan** from the repository root:

   ```powershell
   uv run python -m guide_ingestor scan
   ```

   Before it reads any guide it checks the three models and sends one tiny image to
   `VISION_MODEL` (decision 62). A wrong name or key, or a vision model that gives no text within
   the icon-label limit, stops it with `Model check failed: ...` and exit code 2.
3. **Expect about 1 to 2 hours.** The guides need about 1,300 vision calls (one per distinct
   image that a chunk shows), made one after another, and one embedding call per guide. The last
   line is `indexed=... unchanged=... inactivated=... skipped=... failed=... run_id=...`; the exit
   code is 1 when any guide failed.
4. **Read the failures** in the database (same `psql` call as in *Verify*):

   ```sql
   SELECT source_id, outcome, detail FROM ingestion_items
    WHERE run_id = <run_id> AND outcome NOT IN ('indexed', 'unchanged');
   SELECT status, stats, error FROM ingestion_runs WHERE id = <run_id>;
   ```

   A reason that is only an exception type (for example `OperationalError`) leaves out its
   message on purpose; set `LOG_LEVEL=DEBUG` in `.env` and scan again to log the traceback. In
   `stats`, check `undescribed_images` (images the vision model refused or answered empty,
   decision 58) and `no_revision_cut` (a guide whose revision history was not found; check that
   its staff names are not in its chunks, decision 59).
5. **Re-run to retry.** A second `scan` retries only the failed guides (and new or changed
   files). Indexed guides are `unchanged` and cost nothing, and every description already paid
   for is cached in `kb_images` and reused.
6. **Ctrl+C is safe.** It leaves the run row `running` (without a finish time), but nothing is
   lost: the guides indexed so far are published and their descriptions cached. Scan again.
7. **Check the result.** A second scan after a complete load reports `unchanged=50` and makes no
   AI calls apart from the model check.

Two options for later:

- `scan --rebuild` builds every guide again as a new version, for example after a fix to the
  chunking (decision 61). Cached descriptions are reused, so only the embeddings are paid for.
  `scan --rebuild --guide PAY` rebuilds only that module's guides, country variants included.
- `scan --allow-removals` is needed only when more than half of the active guides are gone from
  `GUIDES_DIR` on purpose. Without it such a scan refuses and changes nothing (decision 60):
  check `GUIDES_DIR` first.

## Search

```powershell
uv run python -m guide_ingestor search "leave balance not showing" --company 42
```

The query is masked first (spec section 6). The first search in a process loads the language
model for the name layer, which takes about 5 to 10 seconds and leaves the process holding about
700 MB; the CLI runs one search per process, so it pays this every time. A long-running service
should mask a short text once at start-up to warm it. A missing spaCy model, or a
`MASKING_CLIENT_PATTERNS_FILE` that is set but missing or invalid, stops the search with a message
and exit code 2.

## Later schema changes

`alembic_version` is already at `0001`, so future migrations apply with:

```powershell
uv run alembic upgrade head
```

Do not edit these SQL files for new changes; add an Alembic migration instead.
