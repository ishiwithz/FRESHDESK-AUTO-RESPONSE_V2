# Build phases

From the project kickoff, plus Phase 2b (guide admin UI, spec §4.7). Build order: 0, 1, 2, 3, 4, 5,
then 2b (owner, 2026-10-09).
**Delivery 1** (owner, 2026-10-10) = Phase 2 + Phase 3 on the machine's PostgreSQL, run natively with `uv`;
Phase 2b is deferred as a later improvement (decisions 35–38). The spec is `docs/design.md`;
rules are in `CLAUDE.md`.
**Demo order:** Phases 2 and 3 are done, so `search` works on the real guides. Phase 4 (ticket ingestor)
and Phase 2b (admin UI) are on hold; the reply assistant is built next.

## How each phase runs
1. Write the phase's implementation plan (`docs/superpowers/plans/`); the owner approves it.
2. Execute it with subagent-driven development: one fresh implementer per task, a review after each
   task, a whole-phase review at the end. Tasks inside a phase run without pausing.
3. The phase is done when ruff, mypy and its tests pass — show the output. Commit, then stop with a short
   summary and anything needed from the owner.

## Non-negotiables
Freshdesk GET only · mask before any OpenAI call or DB write · Closed (5) tickets only · private notes
ignored · one active record per ticket ID with atomic version swap · never delete rows, only inactivate ·
no real personal data in the repo · no OpenAI/Freshdesk calls in tests · only `Admin` changes guides.

## Phase 0 — Skeleton
pyproject, Dockerfile (Python 3.12 slim, spaCy model baked in), docker-compose.yml, `.env.example`,
`.gitignore`, `kb_core/config.py` (pydantic-settings for every key in spec §9), `kb_core/db.py`, Alembic
with migration 0001 exactly as spec §7 (seed `modules` with ABS → Absence). Typer CLIs with all commands
from spec §10 as stubs. Done when `docker compose up -d --build` starts, `migrate` succeeds, and
`\d kb_chunks` shows the schema.

## Phase 1 — Core storage, AI adapter, search
`kb_core/ai.py` (OpenAI embeddings with `dimensions=1024`, structured-output chat, image description,
Batch API helper, model check at startup) plus a deterministic fake for tests. `kb_core/store.py`
(insert document + chunks, atomic version swap, inactivate with reason, run/item logging).
`kb_core/search.py` (spec §8: vector + full-text, RRF k=60, module widening, error-message boost,
scope switch, 5-year filter, iterative scan). Integration tests against real Postgres with the fake adapter.

## Phase 2 — Guide ingestor
Scan + SHA-256 change detection (spec §4.1, including the advisory lock and read-once rule), `PdfParser`
interface with pymupdf4llm implementation, header/footer stripping, front-matter and revision-history
skipping, heading detection confirmed by the TOC, splitting rules (§4.3), special sections (§4.4), images
(§4.5) with description cache, cross-reference links. Integration test on the sample PDF: counts within
±10% of §4.6; Appendix A becomes per-screen `error_messages` chunks; no chunk exceeds 800 tokens; no
header/footer text in any chunk. `search` CLI output that is easy to read (rank, score, heading path,
first 200 chars).

## Phase 3 — Masking — done (2026-10-11)
`kb_core/masking/` with the five layers (§6), numbered placeholders, `MaskedText` type, allow-list
(auto-built from guide headings and bold UI terms + `allowlist.txt`), one module per common pattern
(email, phone, ID-like code, money, date of birth) marked `verified=False`. Country-specific formats
(spec §6 table) are deferred until the owner asks (decision 33). `MaskedText` already exists (Phase 1);
Phase 3 replaced the refusing default masker: `search()` masks every query for real (decision 73).
Unit tests for every pattern (positives and near-misses) and a synthetic leak test (fail if any fake
name/ID/salary survives). Wire the leak check helper for LLM output.

## Phase 4 — Ticket ingestor
GET-only Freshdesk client with token bucket, 429 Retry-After, tenacity retries, call audit log. Daily
window logic (Asia/Colombo → UTC), catch-up via `sync_state`, `sync --date`, pipeline §5.3 (clean → hash →
identity check → mask → distill with JSON schema → leak check → embed → upsert), change table §5.4,
monthly clean-up, `ticket <id> --dry-run`, backfill stub. Distillation prompt in
`ticket_ingestor/prompts/distill.md`. Tests with recorded Freshdesk JSON fixtures for: new, unchanged,
changed replies, reopened, merged, spam, private-note-only change (must be `unchanged`), closed > 5 years
ago, resolved-not-closed (must be ignored). A test asserts the client has no non-GET methods.

## Phase 5 — Eval and docs
`tests/eval` harness (recall@5, first-correct rank, results saved per run) with an empty test-set
template. README with setup, `.env`, commands, how to add a guide (copy it into the guides folder; the admin page arrives in Phase 2b).
`docs/decisions.md` kept current.

## Phase 2b — Guide admin UI (`kb-admin`) — deferred: a later improvement (owner, 2026-10-10)
Spec §4.7 and migration 0002: `admin_ui` package (FastAPI + Jinja2), Admin seeding and
`reset-admin-password`, email users (viewer), argon2id, lockout, server-side sessions, CSRF, security
headers, upload / replace / remove / scan-now with `_removed/` archive and `guide_scan_requests`, the
guide-ingestor request poll, audit log, Compose service with an explicit environment list. Tests per spec §11.
