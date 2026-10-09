# CLAUDE.md — PeoplesHR Knowledge Base Services

## What this repo is
Two Python ingestion services (`guide_ingestor`, `ticket_ingestor`) and a shared package (`kb_core`)
that build a PostgreSQL + pgvector knowledge base from PeoplesHR user-guide PDFs and Freshdesk tickets
closed the previous day, plus a small web app (`admin_ui`, container `kb-admin`) where the Admin
uploads, replaces and removes guides. A separate reply service (not in this repo) will call `kb_core.search()`.

**The spec is `docs/design.md`. Read it before any task. Do not change decisions in it without asking.**

## Hard rules (never break)
1. **Freshdesk is read-only.** The Freshdesk client issues GET requests only. Never add POST/PUT/PATCH/DELETE.
2. **Mask before OpenAI.** No ticket text reaches OpenAI or the database unless it went through
   `kb_core.masking` first. Ticket-related AI adapter methods accept only `MaskedText`.
3. **Closed tickets only** (status 5). Never ingest Resolved (4) or other statuses.
4. **Public replies only.** Drop private notes (`private == true`) and attachments.
5. **One active record per ticket ID.** Same content hash → skip. Changed → new version, swapped atomically.
6. **Never delete KB rows.** Superseded, reopened, merged, spam, removed and >5-year-old records become inactive.
7. **No real personal or ticket data in the repo** — fixtures are synthetic. No secrets in code; use `.env`.
8. Guide PDFs in `data/user-guides/` and images in `data/images/` are git-ignored.
9. **Only the single `Admin` account changes guides** (upload / replace / remove) and manages users;
   email users view only. Permissions are checked server-side on every route. `kb-admin` never
   receives `OPENAI_API_KEY` or `FRESHDESK_API_KEY`, and removed guides are moved to `_removed/`, never deleted.

## Stack
Python 3.12 · psycopg 3 + pgvector · Alembic · pydantic-settings · httpx + tenacity · openai ·
pymupdf4llm (behind a `PdfParser` interface; Docling must be swappable) · presidio-analyzer + spaCy
`en_core_web_lg` · tiktoken · APScheduler · Typer · FastAPI + Jinja2 + uvicorn · argon2-cffi ·
pytest · ruff · mypy · uv. Docker Compose with `pgvector/pgvector:pg17`.

## Commands
- Start: `docker compose up -d --build`
- Migrate: `docker compose run --rm migrate`
- Guides now: `docker compose run --rm kb-guide-ingestor scan`
- Tickets for a day: `docker compose run --rm kb-ticket-ingestor sync --date 2026-10-06`
- One ticket, no writes: `docker compose run --rm kb-ticket-ingestor ticket 12345 --dry-run`
- Search: `docker compose run --rm kb-guide-ingestor search "leave balance not showing" --company 42`
- Admin page: `http://127.0.0.1:8080` (log in as `Admin`; first login forces a password change)
- Reset Admin password: `docker compose run --rm kb-admin reset-admin-password`
- Tests: `pytest -q` (unit) · `pytest -q tests/integration` (needs Postgres) · `pytest tests/eval`
- Lint/type: `ruff check . && ruff format --check . && mypy kb_core guide_ingestor ticket_ingestor admin_ui`
- Build phases, in order (0, 1, 2, 3, 4, 5, 2b — the admin UI is built last): `docs/build-phases.md`

## How to work
- Use plan mode for each phase: show the plan, wait for approval, then implement.
- Work in small, reviewable steps; one commit per coherent change with a clear message.
- Write tests with the code. A phase is done only when ruff, mypy and its tests pass — show the output.
- Use the fake AI adapter in tests; never call OpenAI or Freshdesk from tests.
- When the spec is silent or ambiguous, ask instead of guessing. Record decisions in `docs/decisions.md`.
- Keep functions small and typed; log with structured fields (run_id, ticket_id, file, outcome).
- Times: store UTC in the DB; business windows (daily sync, clean-up) use Asia/Colombo.
