# CLAUDE.md — PeoplesHR Reply Drafting (V2, WeKnora)

## What this repo is
V2 of the PeoplesHR Freshdesk auto-response project. V1 (`FRESHDESK-AUTO-RESPONSE_V1`, tag
`v1-final`) built its own PostgreSQL + pgvector knowledge base, embeddings and reply drafting plus a
review portal. In V2 those parts are **WeKnora's**: its knowledge bases, its embedding and reply
models, its reply agent. This repo is the glue around WeKnora:

- `draft_service` — for each Open / Pending ticket: read the company's product version, map it to a
  WeKnora knowledge base, mask the ticket, ask WeKnora's reply agent, validate the reply, put the
  real names back, post it as a Freshdesk **private note**.
- `feedback_service` — daily: for tickets a team lead reviewed and closed, read the rating note and
  the final public reply, mask them, log rating and edit size, and add the case to the WeKnora KB.
- `kb_core` — shared: settings, logging, scheduler helpers and the masking package (`kb_core.masking`).

Team leads review the AI note inside Freshdesk. There is no login to our system.
PostgreSQL holds only audit and ratings (AI note ID, ticket ID, version).

Phase 1 drives the draft service from a small operator page (`draft_service/web.py`): ticket list
with a company filter, ticket details, a Draft button and a Send button. It listens on `127.0.0.1`
only, every POST needs the page's form token, and tickets and drafts are held in memory only.

**The spec is `docs/design.md` (DRAFT, drawn from `docs/architecture-diagram-weknora.svg`).
Read it before any task. Do not change decisions in it without asking.**

## Hard rules (never break)
1. **Freshdesk is read-only, except one write.** All Freshdesk calls are GET, except
   `draft_service/freshdesk.py` `add_private_note` (`POST /tickets/{id}/notes`, always
   `private: true`). Never add any other POST/PUT/PATCH/DELETE.
2. **Mask before anything leaves our server.** No ticket text reaches WeKnora, any model or the
   database unless it went through `kb_core.masking` first. Real names are put back only after the
   reply is validated, on our server.
3. **Public replies only.** Drop private notes (`private == true`) and attachments from anything
   sent to WeKnora. (The feedback service reads our own AI note and rating note only to rate, never
   to learn from.)
4. **Never delete knowledge-base content.** Retire a case by marking it, not deleting it.
5. **No real personal or ticket data in the repo** — fixtures are synthetic. No secrets in code;
   use `.env` (git-ignored).
6. **WeKnora session per ticket, deleted after use**; its title holds only the ticket ID.
7. The WeKnora API key used by the draft service can read the KB list; only the feedback service
   adds cases.

## Stack
Python 3.12 · psycopg 3 · pydantic-settings · httpx + tenacity · presidio-analyzer + spaCy
`en_core_web_lg` · APScheduler · Typer · pytest · ruff · mypy · uv. WeKnora runs as a separate
service (`WEKNORA_BASE_URL`, `WEKNORA_API_KEY`).

## Commands
- Install: `uv sync`
- Tests: `uv run pytest -q`
- Lint/type: `uv run ruff check . && uv run ruff format --check . && uv run mypy kb_core draft_service feedback_service`
- Use `uv run --offline …` when the network is flaky (the lock is fully synced).
- Draft service: `uv run python -m draft_service --help` (commands arrive phase by phase)
- Operator page: `uv run python -m draft_service serve` → http://127.0.0.1:8000
- Build phases: `docs/build-phases.md`

## How to work
- Use plan mode for each phase: show the plan, wait for approval, then implement.
- Report each finished phase, then wait for an explicit go before planning the next.
- Work in small, reviewable steps; one commit per coherent change with a clear message.
- Write tests with the code. A phase is done only when ruff, mypy and its tests pass — show the output.
- Use fakes in tests; never call WeKnora or Freshdesk from tests.
- When the spec is silent or ambiguous, ask instead of guessing. Record decisions in `docs/decisions.md`.
- Keep functions small and typed; log with structured fields (run_id, ticket_id, outcome).
- Times: store UTC in the DB; business windows (daily sync) use Asia/Colombo.
