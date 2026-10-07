# PeoplesHR Knowledge Base Services — Design Spec

Status: approved design, 7 Oct 2026. This file is the source of truth for the build.
If the code and this file disagree, stop and ask before changing either.

## 1. Purpose and scope

Build the **knowledge base (KB)** used by a separate reply service that drafts answers to new
Freshdesk tickets for the PeoplesHR product (hSenid Business Solutions). The KB is filled by two
Python ingestion services and stored in PostgreSQL + pgvector.

In scope:
- `kb-guide-ingestor`: loads PeoplesHR user-guide PDFs from a folder.
- `kb-ticket-ingestor`: loads Freshdesk tickets **closed** the previous day.
- `kb_core`: shared package for masking, chunking, embedding, storage and search.
- `kb_core.search()`: the function the reply service will call (the reply service itself is out of scope).

Out of scope now: the reply service, review UI, webhooks, Redis/queues, Kubernetes, history backfill
(keep the command stub), client product-version filtering.

## 2. Decisions

| Topic | Decision |
| --- | --- |
| Sources | PeoplesHR user guides (PDF) + Freshdesk tickets with status **Closed (5) only**. Resolved (4) tickets are never used. |
| Language / runtime | Python 3.12; Docker Compose locally |
| Database | PostgreSQL 17 + pgvector 0.8+; hybrid search (vector + Postgres full-text) |
| AI provider | OpenAI API for embeddings, ticket distillation and image descriptions, in dev and prod |
| Guide location | Folder mounted read-only into the container; new / changed / removed files detected by SHA-256 |
| Guide module | From the file name pattern `HBS-HRM-<MODULE>-UGD` (e.g. `ABS` = Absence). All guides follow it. |
| Guide scope | Shared by all clients; no company tag |
| Ticket sync | Daily at 02:00 Asia/Colombo: tickets **closed during the previous calendar day** (Asia/Colombo), ~80–100/day. Automatic catch-up of missed days. No history backfill now. |
| Ticket content | Description + **public** replies only. Agents' private notes are ignored. Attachments ignored. |
| Ticket identity | Freshdesk ticket ID is the key. One active record per ticket ID. Re-synced ticket: compare content hash; unchanged → skip; changed → new version replaces old one atomically. |
| Ticket age limit | Tickets closed more than **5 years** ago are never used in answers (search-time filter) and are marked inactive by a monthly clean-up (inactivate, never delete). |
| Personal data | Masked on our server before any ticket text is sent to OpenAI or stored. One-way masking. |
| Client scope | `TICKET_KB_SCOPE`: `same_company` (default) / `same_company_first` / `all`, applied at search time |
| Cache / queue | None. Postgres tables hold job state. |
| Product version | Ignored for now; guide product/doc version kept in metadata for later. |

## 3. Architecture

```
User guide PDFs ──> kb-guide-ingestor ──┐
(folder, read-only)                       ├──> kb_core (mask, chunk, describe images, embed, upsert, search) ──> PostgreSQL + pgvector
Freshdesk (GET only) ─> kb-ticket-ingestor┘                │                                                        ▲
                                                           └── masked text only ──> OpenAI API                      │
                                                                                     Reply service (later) ── search()
```

Only `kb_core` talks to OpenAI, and only with masked ticket text. One Docker image, two containers
with different commands.

## 4. Guide ingestion service (`kb-guide-ingestor`)

### 4.1 Folder scan and change detection
Each run (daily via scheduler, or `scan` on demand):
1. List every `*.pdf` in `GUIDES_DIR`, compute SHA-256.
2. New file → ingest. 3. Same name, new hash → ingest as new version, then in ONE transaction make it
   active and mark the old version + chunks inactive. 4. File removed → mark document + chunks inactive.
5. Unchanged → skip, no API calls.
- Module code: regex **search** (not full match) `HBS-HRM-(?P<module>[A-Z]+)-UGD` on the file name.
  No match → skip and report; never guess. `modules` table maps code → name (seed `ABS` → `Absence`;
  unknown codes are inserted with name = code and reported).

### 4.2 Parsing
- Put PDF parsing behind an interface (`PdfParser`) with a pymupdf4llm implementation first.
  Licence is an open question (PyMuPDF is AGPL-3.0); Docling (MIT) must be swappable without touching
  chunking.
- Skip: cover, copyright page, table of contents, list of figures, document revision history table
  (it lists staff names; in the Absence guide it follows Appendix A near the end).
- Strip the running header/footer on every page: doc code (e.g. `HRM-HBS-ABS-UGD`), `Page X of N`,
  `External | Confidential`, horizontal rule lines.
- Keep as document metadata: product version (e.g. `10.2000.0`), document version (e.g. `V 3.0.0`).

### 4.3 Splitting rules
1. One numbered section = one chunk. Headings use Word numbering up to 4 levels: `3.1.1.2 Eligibility Configuration`.
   Use the TOC entries to confirm real headings (avoid matching numbered list steps).
2. Prefix every chunk's `embed_text` with its heading path:
   `PeoplesHR > Absence > 3.3 Application > 3.3.1 Leave Application`.
3. Heading-only sections (almost no text) are not chunks; their titles live on in children's heading paths.
4. Sections > `MAX_CHUNK_TOKENS` (800, tiktoken) are split at numbered steps or bold sub-headings, never
   inside a step; each piece keeps the heading path.
5. Target 150–800 tokens.
6. Cross-references like "Refer to the Document HBS-HRM-SOL (Eligibility Configurator)" → rows in
   `kb_document_links` (target_code `HBS-HRM-SOL`).

### 4.4 Special sections
| Section | Storage |
| --- | --- |
| Appendix A "Error and Information Messages" (table: Page/screen → messages, ~100 messages) | One chunk per screen, messages verbatim, `chunk_type='error_messages'` |
| Chapter 7 "Leave Entitlement Parameters" (multi-page table: Parameter, Description, Result, If Null) | Small groups of rows, each repeating the header, `chunk_type='table_rows'` |
| NOTE boxes (shaded single-cell tables) | Kept inline as text in their section; never separate chunks |

### 4.5 Images
- Extract embedded images with page number and position (which section/step they belong to).
- Classify: **screenshot** (≥ 300×150 px), **icon** (small inline image, e.g. button icon inside a step),
  **decorative** (logo, image repeated on many pages, colour-palette pickers). Skip decorative.
- Screenshots: vision model describes them with surrounding text as context; insert the description
  at the image position in the chunk text: `[Screenshot: …]`.
- Icons: short label inserted inline: "Click on [Edit icon] button".
- Cache descriptions in `kb_images` by image hash (reused across guides and versions).
- Save image files under `IMAGES_DIR/<hash>.png`; link via `kb_chunk_images`.
- Flowcharts drawn as Word shapes are vector graphics → ignored (deferred).

### 4.6 Measured facts from the sample guide (use as test expectations)
`HBS-HRM-ABS-UGD.pdf` (Absence): 152 pages, Word-generated, tagged PDF. TOC pp. 3–5, list of figures
after it. ~119 numbered sections, ~37,500 tokens of body text, median section ~145 tokens, 33 heading-only
sections, 10 sections > 800 tokens (largest: 3.2.2.3 Leave Type ~2,700; 3.3.1 Leave Application ~1,900).
22 unique large images (screenshots, mostly pp. 115–128 Dashboards), ~94 unique small images.
26 figures, mostly vector flowcharts. Chapter 7 tables pp. 139–145. Appendix A pp. 146 onward.
Tolerate ±10% on counts in tests.

## 5. Ticket ingestion service (`kb-ticket-ingestor`)

### 5.1 When it runs
| Mode | When | Behaviour |
| --- | --- | --- |
| Daily sync | 02:00 Asia/Colombo | Window = previous calendar day 00:00–23:59:59 Asia/Colombo (convert to UTC for the API). List tickets with `updated_since` = window start, `include=stats`, `order_by=updated_at`, `order_type=asc`, `per_page=100`, paging to the end. Keep status 5 whose `stats.closed_at` is inside the window. |
| Catch-up | Automatic | `sync_state('freshdesk_daily').cursor.last_completed_day`; the next run processes every missed day in order. A day is marked complete only when it finishes. |
| One day on demand | `sync --date YYYY-MM-DD` | Re-runs that day (idempotent). |
| Backfill | Not now | Keep `backfill --from YYYY-MM` as a stub that exits with "not enabled"; when built it must respect the 5-year limit. |
| Monthly clean-up | 1st of month, 03:00 | Mark tickets with `closed_at < current_date - TICKET_MAX_AGE_YEARS years` inactive (`status_reason='age_limit'`). Never delete. |

Also in each daily run: tickets updated in the window that already exist in the KB but are no longer
Closed (reopened), deleted, or spam → mark inactive.

### 5.2 Freshdesk client
- **GET only.** The class implements no POST/PUT/PATCH/DELETE; a unit test fails if one appears.
- Basic auth with API key. Token-bucket limiter at `FRESHDESK_CALLS_PER_MINUTE` (default 30).
  Honour HTTP 429 `Retry-After`; retry 5xx with tenacity (exponential backoff).
- Ticket: `GET /api/v2/tickets/{id}`; conversations: `GET /api/v2/tickets/{id}/conversations` (paginate).
  Drop conversations with `private == true`. Use `description_text` / `body_text`.
- Log method, path, status for every call (audit that we never write).

### 5.3 Pipeline for one ticket
1. Fetch ticket + public conversations.
2. Skip spam, deleted, and tickets merged into another (detect from Freshdesk's merge note; verify the
   exact signal against the API and document it).
3. Clean: strip HTML, signatures, quoted earlier replies, auto-replies, thank-you-only messages.
4. **Content hash** = SHA-256 of cleaned description + public replies (in order). Status/tag/priority changes
   do not change it.
5. Identity check by ticket ID:
   - no active record → process as version 1;
   - active record with same hash → skip (no OpenAI calls), outcome `unchanged`;
   - active record with different hash → process as next version; in ONE transaction insert new version,
     make it active, mark old version + chunks inactive.
6. Mask (section 6).
7. Distill with the LLM using structured output (JSON schema):
   `is_useful: bool, problem: str, cause: str|null, resolution_steps: list[str], module: str|null,
   category: str|null, guide_sections_mentioned: list[str]`.
   Not useful ("no response from client", duplicates, spam) → store document with `status='skipped'`, no chunks.
8. Leak check: run the masking detectors on the LLM output; any hit → `status='held'`, no chunks.
9. Embed `Module: <name>. Problem: <problem>`; chunk `content` = problem + cause + resolution steps.
10. Upsert `kb_documents` (source_id = ticket ID, company_id, metadata: ticket status, closed_at,
    freshdesk URL) and one `kb_chunks` row (`chunk_type='ticket'`, `closed_at`, `company_id`, `module_code`).
- Never store raw ticket text in the KB.
- Use the OpenAI Batch API for distillation when `USE_BATCH_API=true`; fall back to sync calls for
  `--dry-run` and single-ticket runs.

### 5.4 Change table
| Event | Effect |
| --- | --- |
| Reopened (status no longer Closed) | Active record → inactive (`reopened`) |
| Closed again, replies changed | New version replaces old (no duplicate) |
| Closed again, replies unchanged | Skip |
| Merged into another ticket | Inactive (`merged`); surviving ticket indexed |
| Deleted or spam | Inactive |
| Closed > 5 years ago | Excluded from search immediately; inactive at monthly clean-up |

## 6. Personal data masking (`kb_core.masking`)

Runs on our server before any ticket text goes to OpenAI or the DB. Also used on search queries.
Implement a `MaskedText` type (e.g. a frozen dataclass or `NewType` checked at runtime) returned only by the
masker; the OpenAI adapter's ticket-related methods accept only `MaskedText`.

Layers, in order:
1. **Known values from Freshdesk**: requester name/email/phone, agent names, client company name, names of
   that company's other contacts. Exact, case-insensitive.
2. **Patterns**: emails, phones, IDs, money, dates of birth (table below).
3. **Per-client patterns**: optional regex per company for employee numbers (config table/file).
4. **Name detection**: Presidio Analyzer + spaCy `en_core_web_lg`.
5. **Catch-all**: any run of ≥ 8 digits not on the allow-list.

Placeholders numbered and consistent within one ticket: `<PERSON_1>`, `<EMAIL_1>`, `<PHONE_1>`,
`<NATIONAL_ID_1>`, `<EMPLOYEE_ID_1>`, `<AMOUNT_1>`, `<COMPANY_1>`, `<DOB_1>`, `<NUMBER_1>`.
Mapping is not stored (one-way).

**Allow-list** (never masked): PeoplesHR module names, screen names and field labels — built automatically
from guide headings and bold UI terms, plus a hand-kept `allowlist.txt`.

| Country | Phone | Formats |
| --- | --- | --- |
| Sri Lanka | +94 | NIC old (9 digits + V/X), new (12 digits); EPF/ETF numbers |
| Bangladesh | +880 | NID (10, 13 or 17 digits); TIN |
| Brunei | +673 | Smart ID / IC (e.g. `01-234567`) |
| Philippines | +63 | PhilSys; TIN; SSS; PhilHealth; Pag-IBIG |
| Indonesia | +62 | NIK (16 digits); NPWP; BPJS numbers |
| Maldives | +960 | National ID (`A` + 6 digits) |

Money: amounts with a currency (LKR/Rs, BDT/Tk, BND/B$, PHP/₱, IDR/Rp, MVR/Rf, USD) or near pay words
(salary, basic, allowance). Each pattern lives in its own small module with unit tests (positives and
near-misses). Patterns must be confirmed against real samples before go-live — mark them `verified=False`
in code until then.

## 7. Database schema (Alembic migration 0001)

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE modules (
  code  text PRIMARY KEY,
  name  text NOT NULL
);

CREATE TABLE kb_documents (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_type   text NOT NULL CHECK (source_type IN ('guide','ticket')),
  source_id     text NOT NULL,             -- guide file name, or Freshdesk ticket ID
  version       int  NOT NULL DEFAULT 1,
  title         text NOT NULL,
  module_code   text REFERENCES modules(code),
  company_id    bigint,                    -- Freshdesk company; NULL for guides
  content_hash  text NOT NULL,             -- guides: file SHA-256; tickets: cleaned description + public replies
  status        text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','inactive','skipped','held')),
  status_reason text,                      -- 'reopened','merged','spam','deleted','age_limit','not_useful','leak_check','superseded','file_removed'
  metadata      jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_type, source_id, version)
);
CREATE UNIQUE INDEX kb_documents_one_active
  ON kb_documents (source_type, source_id) WHERE status = 'active';

CREATE TABLE kb_chunks (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id     uuid NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
  chunk_index     int  NOT NULL,
  chunk_type      text NOT NULL CHECK (chunk_type IN ('section','error_messages','table_rows','ticket')),
  heading_path    text,
  section_number  text,
  page_from       int,
  page_to         int,
  embed_text      text NOT NULL,
  content         text NOT NULL,
  module_code     text,
  company_id      bigint,
  closed_at       date,                    -- tickets only; drives the 5-year limit
  is_active       boolean NOT NULL DEFAULT true,
  embedding       vector(1024) NOT NULL,
  embedding_model text NOT NULL,           -- e.g. 'text-embedding-3-large@1024'
  tsv             tsvector GENERATED ALWAYS AS
                  (to_tsvector('english', coalesce(heading_path,'') || ' ' || content)) STORED,
  metadata        jsonb NOT NULL DEFAULT '{}',
  UNIQUE (document_id, chunk_index)
);
CREATE INDEX kb_chunks_embedding ON kb_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX kb_chunks_tsv       ON kb_chunks USING gin (tsv);
CREATE INDEX kb_chunks_filter    ON kb_chunks (module_code, company_id) WHERE is_active;

CREATE TABLE kb_images (
  image_hash   text PRIMARY KEY,
  kind         text NOT NULL CHECK (kind IN ('screenshot','icon','decorative')),
  description  text,
  file_path    text NOT NULL,
  model        text,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE kb_chunk_images (
  chunk_id    uuid REFERENCES kb_chunks(id) ON DELETE CASCADE,
  image_hash  text REFERENCES kb_images(image_hash),
  position    int NOT NULL,
  PRIMARY KEY (chunk_id, image_hash, position)
);

CREATE TABLE kb_document_links (
  from_document uuid REFERENCES kb_documents(id) ON DELETE CASCADE,
  target_code   text NOT NULL,
  link_text     text,
  PRIMARY KEY (from_document, target_code)
);

CREATE TABLE sync_state (
  name        text PRIMARY KEY,            -- 'freshdesk_daily'
  watermark   timestamptz,
  cursor      jsonb,                       -- {"last_completed_day": "2026-10-06"}
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ingestion_runs (
  id           bigserial PRIMARY KEY,
  service      text NOT NULL,              -- 'guide','ticket'
  mode         text NOT NULL,              -- 'scan','daily','day','cleanup','backfill'
  started_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  status       text NOT NULL DEFAULT 'running',
  stats        jsonb NOT NULL DEFAULT '{}',
  error        text
);
CREATE TABLE ingestion_items (
  run_id       bigint REFERENCES ingestion_runs(id),
  source_type  text NOT NULL,
  source_id    text NOT NULL,
  outcome      text NOT NULL,              -- 'indexed','unchanged','skipped','held','inactivated','failed'
  detail       text,
  PRIMARY KEY (run_id, source_type, source_id)
);
```

Version swap rule: insert the new version with `status='inactive'`, write its chunks, then in one
transaction set old → inactive (`superseded`) + its chunks `is_active=false`, and new → active + chunks active.

## 8. Search (`kb_core.search`)

```python
def search(ticket_text: str, company_id: int | None, module_code: str | None,
           k_guides: int = 5, k_tickets: int = 5) -> SearchResult: ...
```
Returns two lists (guides, tickets). Each hit: chunk id, document source_id (ticket ID for tickets),
heading_path / title, content, score, image refs, closed_at (tickets).

1. Mask `ticket_text`, embed it.
2. Per source: vector top 30 (cosine) + full-text top 30 (`websearch_to_tsquery`); only `is_active`.
3. Combine with reciprocal rank fusion (k = 60).
4. Module filter: if `module_code` given, filter to it; if fewer than 3 results, widen to all modules.
5. Error-message boost: if the ticket contains a phrase matching an `error_messages` chunk, put it first.
6. Linked guides: add the matching section of a linked active guide if present.
7. Tickets: apply `TICKET_KB_SCOPE` (same_company / same_company_first / all; no company_id →
   no tickets in same_company) and always `closed_at >= current_date - make_interval(years => TICKET_MAX_AGE_YEARS)`.
Use `SET LOCAL hnsw.iterative_scan = relaxed_order` for filtered vector queries.

## 9. Models and configuration

All model calls go through `kb_core.ai` (one adapter; a fake implementation for tests).

| Step | Default model (configurable) |
| --- | --- |
| Embeddings | `text-embedding-3-large`, `dimensions=1024` |
| Distillation | `LLM_MODEL` (small, cheap model chosen in the cost plan) |
| Image descriptions | `VISION_MODEL` (must accept images; verify at startup) |

Verify model names against the OpenAI API at startup (`models.retrieve`) and fail with a clear message.

`.env` keys (provide `.env.example`):
```
POSTGRES_PASSWORD=
DATABASE_URL=postgresql://kb:${POSTGRES_PASSWORD}@postgres:5432/kb
OPENAI_API_KEY=
OPENAI_BASE_URL=                 # regional endpoint later (Singapore project)
EMBEDDING_MODEL=text-embedding-3-large
EMBEDDING_DIMENSIONS=1024
LLM_MODEL=gpt-6-luna
VISION_MODEL=gpt-6-luna
USE_BATCH_API=true
FRESHDESK_DOMAIN=yourcompany.freshdesk.com
FRESHDESK_API_KEY=
FRESHDESK_CALLS_PER_MINUTE=30
TICKET_STATUSES=5
TICKET_INCLUDE_PRIVATE_NOTES=false
TICKET_KB_SCOPE=same_company
TICKET_MAX_AGE_YEARS=5
GUIDES_DIR=/kb/user-guides
IMAGES_DIR=/kb/images
GUIDE_FILE_PATTERN=HBS-HRM-(?P<module>[A-Z]+)-UGD
MAX_CHUNK_TOKENS=800
TZ=Asia/Colombo
DAILY_SYNC_TIME=02:00
GUIDE_SCAN_TIME=01:30
CLEANUP_DAY_OF_MONTH=1
LOG_LEVEL=INFO
```

## 10. Repository layout and Docker

```
peopleshr-kb/
├── CLAUDE.md
├── docs/design.md
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── pyproject.toml            # uv or pip; ruff, mypy, pytest config
├── data/user-guides/         # PDFs (git-ignored)
├── data/images/              # extracted images (git-ignored)
├── kb_core/  config.py db.py ai.py masking/ chunking.py store.py search.py
├── guide_ingestor/  __main__.py cli.py scan.py pdf_parse.py sections.py images.py
├── ticket_ingestor/ __main__.py cli.py freshdesk.py pipeline.py cleanup.py prompts/distill.md
├── migrations/               # Alembic
└── tests/ unit/ integration/ fixtures/ eval/
```

Compose services: `postgres` (`pgvector/pgvector:pg17`, healthcheck, port bound to 127.0.0.1),
`migrate` (`alembic upgrade head`, runs once), `kb-guide-ingestor` (`python -m guide_ingestor serve`,
guides folder mounted `:ro`, images volume), `kb-ticket-ingestor` (`python -m ticket_ingestor serve`).
Both ingestors use the same image and depend on `migrate` completing. Scheduling inside `serve` with
APScheduler (timezone Asia/Colombo).

CLI (Typer):
- `guide_ingestor serve | scan | search "<text>" [--company ID] [--module ABS]`
- `ticket_ingestor serve | sync [--date YYYY-MM-DD] | ticket <id> [--dry-run] | cleanup | backfill` (stub)
- `--dry-run` prints cleaned, masked text and the distilled JSON without writing to the DB.

## 11. Testing

- Unit: masking patterns (positives + near-misses), chunking rules, RRF, version swap, Freshdesk client
  is GET-only, date-window maths (Asia/Colombo ↔ UTC), hash ignores status/tag changes.
- Integration (real Postgres via the compose service or testcontainers; OpenAI faked): guide scan of the
  sample PDF with the measured counts; ticket sync with recorded Freshdesk JSON fixtures covering new,
  unchanged, changed, reopened, merged, spam, private-note-only, >5-year-old.
- Synthetic leak test: tickets full of fake names/IDs/salaries; fail if any value survives masking.
- Eval harness `tests/eval`: recall@5 and first-correct rank on a JSON test set (to be filled with 50
  masked closed tickets later); results saved per run.
- No real ticket data or real personal data in the repo, ever.

## 12. Open questions (do not block the build; leave TODOs)
- Freshdesk plan (sets API budget).
- PyMuPDF AGPL licence vs Docling.
- OpenAI advanced data controls / Singapore region for production.
- Legal review of cross-border transfer rules.
- Who builds the 50-ticket eval set.
- Exact Freshdesk signal for merged tickets.
