# Build phases

From the project kickoff, re-planned by the owner on 2026-10-13 (decision 77). Build order: 0, 1, 2, 3,
4 (4a, 4b), 5, 6. The spec is `docs/design.md`; rules are in `CLAUDE.md`.
**Delivery 1** (owner, 2026-10-10) = Phase 2 + Phase 3 on the machine's PostgreSQL, run natively with `uv`.
The reply demo (`reply_assistant/`, decision 76) was built for the management demo and is the starting point
of Phase 4a.

## How each phase runs
1. Write the phase's implementation plan (`docs/superpowers/plans/`); the owner approves it.
2. Execute it with subagent-driven development: one fresh implementer per task, a review after each
   task, a whole-phase review at the end. Tasks inside a phase run without pausing.
3. The phase is done when ruff, mypy and its tests pass — show the output. Commit, then stop with a short
   summary and anything needed from the owner. The next phase starts only on the owner's go.

## Non-negotiables
Freshdesk read-only except the approved private note · mask before any OpenAI call or DB write · Closed (5)
tickets only in the knowledge base · private notes ignored · one active record per ticket ID with atomic
version swap · never delete rows, only inactivate · no real personal data or passwords in the repo · no
OpenAI/Freshdesk calls in tests · only `Admin` manages users.

## Phase 0 — Skeleton — done
pyproject, Dockerfile (Python 3.12 slim, spaCy model baked in), docker-compose.yml, `.env.example`,
`.gitignore`, `kb_core/config.py` (pydantic-settings for every key in spec §9), `kb_core/db.py`, Alembic
with migration 0001 exactly as spec §7 (seed `modules` with ABS → Absence). Typer CLIs with all commands
from spec §10 as stubs.

## Phase 1 — Core storage, AI adapter, search — done
`kb_core/ai.py` (OpenAI embeddings with `dimensions=1024`, structured-output chat, image description,
Batch API helper, model check at startup) plus a deterministic fake for tests. `kb_core/store.py`
(insert document + chunks, atomic version swap, inactivate with reason, run/item logging).
`kb_core/search.py` (spec §8: vector + full-text, RRF k=60, module widening, error-message boost,
scope switch, 5-year filter, iterative scan). Integration tests against real Postgres with the fake adapter.

## Phase 2 — Guide ingestor — done
Scan + SHA-256 change detection (spec §4.1), `PdfParser` interface with pymupdf4llm implementation,
header/footer stripping, front-matter and revision-history skipping, heading detection confirmed by the
TOC, splitting rules (§4.3), special sections (§4.4), images (§4.5) with description cache, cross-reference
links, and a readable `search` CLI.

## Phase 3 — Masking — done
`kb_core/masking/` with the five layers (§6), numbered placeholders, `MaskedText` type, allow-list
(guide headings, bold UI terms, `allowlist.txt`), common patterns (email, phone, ID-like code, money, date
of birth). Country-specific formats are deferred until the owner asks (decision 33). `search()` masks
every query (decision 73); the leak check guards LLM output (decision 67).

## Phase 4 — Pilot with human review (2 weeks or about 300 reviewed tickets)
Runs until 2 weeks have passed or about 300 tickets have been reviewed, whichever comes first. Nothing is
sent to customers automatically.

### 4a — Review portal
Builds on `reply_assistant/`.
- **Load:** last week's (Monday–Sunday, Asia/Colombo) Open (2) and Pending (3) tickets of the enabled
  companies are loaded into the portal.
- **Draft:** for each ticket the system masks the text, searches the user guides and drafts a reply in
  this fixed format:

  ```
  Hi,
  [draft reply]
  AI Auto Reply Agent
  ```

- **Review:** the reviewer edits the draft on the page if needed and approves it, or rejects it and writes
  the correct reply. A rejection needs a reason.
- **Post:** an approved draft, or the reviewer's own reply after a rejection, is posted to Freshdesk as a
  **private note** only, and audited.
- **Rating:** every reviewed draft is rated
  - **Approved as-is**: posted unchanged;
  - **Approved with edits**: the reviewer changed the text before posting;
  - **Rejected** (with a reason): the reviewer wrote the reply.

  The page shows the accuracy figures (share of each rating) for the pilot.
- **Search eval** (`tests/eval`): recall@5 and first-correct rank of the guide search on a list of sample
  questions with their expected guide sections (an empty template to start; the support team fills it).
  Results are saved per run. It tells, for a rejected draft, whether search or the drafting was at fault.
- **README** at the end of Phase 4: setup, `.env`, commands, how to add a guide (copy it into the guides
  folder), and how pilot reviewers use the portal.

### 4b — Logins and user management
- A login page. One `Admin` account, created at first start from `ADMIN_DEFAULT_PASSWORD` in `.env`
  (never in the repo), stored as an argon2id hash and changed at first login.
- A user management page, for Admin only: create users, lock and unlock users, reset users' passwords.
- Other users sign in with their corporate e-mail address (`ADMIN_UI_ALLOWED_DOMAINS`) and can review
  tickets: fetch, edit, approve, reject, write replies and rate. Only Admin creates users and resets passwords.
- Permissions are checked on the server for every page and action; lockout after failed logins,
  server-side sessions, CSRF on every form (spec §4.7 security rules).

## Phase 5 — Add past tickets to the knowledge base
The ticket ingestor (spec §5).
- **One-time load:** one year of Closed (5) tickets, masked, distilled and embedded.
- **Schedule:** after that, the previous month's Closed tickets are added once a month.
- **Scope:** each company's history is used only for that company's replies (`TICKET_KB_SCOPE`,
  configurable).
- Read-only Freshdesk client (shared with the reply assistant, which adds only the private note) with
  token bucket, 429 Retry-After, tenacity retries and a call log; window logic (Asia/Colombo → UTC); catch-up
  via `sync_state`; pipeline §5.3 (clean → hash → identity check → mask → distill with JSON schema → leak
  check → embed → upsert); change table §5.4; monthly clean-up of records past `TICKET_MAX_AGE_YEARS`;
  `ticket <id> --dry-run`. Distillation prompt in `ticket_ingestor/prompts/distill.md`.
- Tests with recorded synthetic Freshdesk JSON for: new, unchanged, changed replies, reopened, merged,
  spam, private-note-only change (must be `unchanged`), closed > 5 years ago, resolved-not-closed (must be
  ignored). A test asserts the ingestor's client has no non-GET methods.
- Drafts then use past tickets of the same company as well as the guides.

## Phase 6 — Automation
- **6a:** when a ticket is raised, a draft is added automatically as a private note for the agent to
  review in Freshdesk (Freshdesk webhook or polling; decided in the phase plan). This needs an amendment
  of hard rule 1, since the note is posted without a reviewer's click.
- **6b (later, optional):** fully automatic replies, only for simple, high-confidence ticket types, and
  only if the pilot's accuracy results support it.

## Later improvements (not scheduled)
- **Guide admin page** (old Phase 2b, spec §4.7 and migration 0002): Admin uploads, replaces and removes
  guide PDFs on a web page (with `_removed/` archive and scan-now) instead of copying files into the
  guides folder.
- Country-specific masking formats (decision 33).
