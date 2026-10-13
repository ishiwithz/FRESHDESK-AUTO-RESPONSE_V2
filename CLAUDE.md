# CLAUDE.md — PeoplesHR Knowledge Base Services

## What this repo is
Two Python ingestion services (`guide_ingestor`, `ticket_ingestor`) and a shared package (`kb_core`)
that build a PostgreSQL + pgvector knowledge base from PeoplesHR user-guide PDFs and closed Freshdesk
tickets (one year once, then monthly — Phase 5), plus the review portal (`reply_assistant`): it drafts
replies to open tickets from the knowledge base, and logged-in reviewers approve, edit or reject them;
approved replies go to Freshdesk as private notes (Phase 4 pilot). Only `Admin` manages users. A guide
admin page (`admin_ui`, container `kb-admin`) is a later improvement.

**The spec is `docs/design.md`. Read it before any task. Do not change decisions in it without asking.**

## Hard rules (never break)
1. **Freshdesk is read-only, except one approved write.** The ingestors' Freshdesk clients issue GET
   requests only. The one exception is `reply_assistant/freshdesk.py` `add_private_note`
   (`POST /tickets/{id}/notes`, always `private: true`), called only when a logged-in reviewer
   approves a draft or posts their own reply, and audited. Never add any other POST/PUT/PATCH/DELETE.
   Phase 6a (automatic draft notes) needs an amendment of this rule first.
2. **Mask before OpenAI.** No ticket text reaches OpenAI or the database unless it went through
   `kb_core.masking` first. Ticket-related AI adapter methods accept only `MaskedText`.
3. **Closed tickets only** (status 5). Never ingest Resolved (4) or other statuses.
4. **Public replies only.** Drop private notes (`private == true`) and attachments.
5. **One active record per ticket ID.** Same content hash → skip. Changed → new version, swapped atomically.
6. **Never delete KB rows.** Superseded, reopened, merged, spam, removed and >5-year-old records become inactive.
7. **No real personal or ticket data in the repo** — fixtures are synthetic. No secrets in code; use `.env`.
8. Guide PDFs in `data/user-guides/` and images in `data/images/` are git-ignored.
9. **Only the single `Admin` account manages users** (create, lock/unlock, reset passwords) and, once the
   guide admin page exists, changes guides. Other users sign in with their corporate e-mail and review
   tickets. Permissions are checked server-side on every route. The Admin password lives only in
   `.env` (`ADMIN_DEFAULT_PASSWORD`) and as an argon2id hash, never in the repo. `kb-admin` never
   receives `OPENAI_API_KEY` or `FRESHDESK_API_KEY`, and removed guides are moved to `_removed/`, never deleted.

## Stack
Python 3.12 · psycopg 3 + pgvector · Alembic · pydantic-settings · httpx + tenacity · openai ·
pymupdf4llm (behind a `PdfParser` interface; Docling must be swappable) · presidio-analyzer + spaCy
`en_core_web_lg` · tiktoken · APScheduler · Typer · FastAPI + Jinja2 + uvicorn · argon2-cffi ·
pytest · ruff · mypy · uv. PostgreSQL 18 + pgvector on the host (Delivery 1); Docker Compose
`pgvector/pgvector:pg17` only for the integration-test database.

## Commands
Delivery 1 runs natively against the machine's PostgreSQL (see `scripts/README.md`):
- Fresh database (once): `powershell -ExecutionPolicy Bypass -File scripts/setup_database.ps1`
- Later migrations: `uv run alembic upgrade head`
- Guides now: `uv run python -m guide_ingestor scan` · scheduled: `uv run python -m guide_ingestor serve`
- Search: `uv run python -m guide_ingestor search "leave balance not showing" --company 42`
- Past tickets (Phase 5): `uv run python -m ticket_ingestor sync …` (one-year load, then monthly)
- One ticket, no writes: `uv run python -m ticket_ingestor ticket 12345 --dry-run` (Phase 5)
- Test database: `docker compose up -d postgres` (127.0.0.1:5433, throwaway)
- Tests: `uv run pytest -q` (unit) · `uv run pytest -q tests/integration` (needs the test database)
- Search eval: `uv run python -m tests.eval.run` (calls the embedding model, so it is not part of pytest; real questions in git-ignored `data/eval/questions.yaml`, template `tests/eval/questions.example.yaml`)
- Lint/type: `uv run ruff check . && uv run ruff format --check . && uv run mypy kb_core guide_ingestor ticket_ingestor admin_ui reply_assistant`
- Use `uv run --offline …` when the network is flaky (the lock is fully synced).
- Review portal: `uv run python -m reply_assistant serve` (http://127.0.0.1:8090) ·
  dry run: `uv run python -m reply_assistant draft --mask-only` · logins and user management: Phase 4b
- Build phases: `docs/build-phases.md` — 0–3 done; 4 pilot (4a portal, 4b logins); 5 past tickets;
  6 automation; the guide admin page is a later improvement

## How to work
- Use plan mode for each phase: show the plan, wait for approval, then implement.
- Work in small, reviewable steps; one commit per coherent change with a clear message.
- Write tests with the code. A phase is done only when ruff, mypy and its tests pass — show the output.
- Use the fake AI adapter in tests; never call OpenAI or Freshdesk from tests.
- When the spec is silent or ambiguous, ask instead of guessing. Record decisions in `docs/decisions.md`.
- Keep functions small and typed; log with structured fields (run_id, ticket_id, file, outcome).
- Times: store UTC in the DB; business windows (daily sync, clean-up) use Asia/Colombo.
