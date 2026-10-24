# PeoplesHR Knowledge Base Services — Design Spec

Status: approved design, 7 Oct 2026. Amended 7 Oct 2026: guide admin UI (§4.7, migration 0002),
any-word full-text matching (§8). Amended 9 Oct 2026: masking uses common patterns for every country;
country-specific formats deferred (§6). Amended 10 Oct 2026 (Delivery 1): the machine's PostgreSQL,
native `uv run` services, guide subfolders and file-name rule, `scripts/` for a fresh database (§2, §4.1,
§4.6, §9, §10); the admin UI is deferred (§1). This file is the source of truth for the build.
If the code and this file disagree, stop and ask before changing either.
Choices made where this spec is silent are recorded in `docs/decisions.md`.

## 1. Purpose and scope

Build the **knowledge base (KB)** used by a separate reply service that drafts answers to new
Freshdesk tickets for the PeoplesHR product (hSenid Business Solutions). The KB is filled by two
Python ingestion services and stored in PostgreSQL + pgvector.

In scope:
- `kb-guide-ingestor`: loads PeoplesHR user-guide PDFs from a folder.
- `kb-ticket-ingestor`: loads Freshdesk tickets **closed** in the last year once, then the previous
  month's closed tickets every month (Phase 5, decision 77).
- `kb_core`: shared package for masking, chunking, embedding, storage and search.
- `kb_core.search()`: the function the reply service calls.
- The review portal (`reply_assistant`, Phase 4 pilot; `docs/build-phases.md` and the reply-assistant
  design): drafts replies to open tickets, which logged-in reviewers approve, edit or reject; approved
  replies are posted as Freshdesk private notes.
- `kb-admin` (**deferred** — a later improvement, not part of Delivery 1): a small web page where the
  single `Admin` account uploads, replaces and removes user
  guides; staff with official email accounts can view the guide list and ingest status (§4.7).

Out of scope now: automatic draft notes and automatic replies (Phase 6), webhooks, Redis/queues,
Kubernetes, client product-version filtering.

## 2. Decisions

| Topic | Decision |
| --- | --- |
| Sources | PeoplesHR user guides (PDF) + Freshdesk tickets with status **Closed (5) only**. Resolved (4) tickets are never used. |
| Language / runtime | Python 3.12; services run natively on the host with `uv run`; Docker Compose only provides the throwaway test database (Delivery 1) |
| Database | PostgreSQL 17+ (Delivery 1: the machine's PostgreSQL 18) + pgvector 0.8+; hybrid search (vector + Postgres full-text). A fresh database is created with `scripts/` (§10). |
| AI provider | OpenAI API for embeddings, ticket distillation and image descriptions, in dev and prod |
| Guide location | Folder `GUIDES_DIR` with one subfolder per module, one PDF each; loaded by `scan` (Delivery 1: once); new / changed / removed files detected by SHA-256. Writing it through `kb-admin` is deferred with §4.7. |
| Guide admin UI | **Deferred** (later improvement). `kb-admin` web page (§4.7). Only the single `Admin` account changes guides and manages users; email users (`@peopleshr.com`, `@hsenidbiz.com`) view only. Served as HTTP behind the company reverse proxy, which provides HTTPS. |
| Guide module | From the file name: the first code after `HBS-HRM` or `HRM-HBS` (`ABS`, `PAY`, `MOBILEAPP`, …); a country suffix (`PHIL`, `IDN`, `SL`) is kept as metadata, so country variants share the base module. Module names come from the folder names (§4.1). |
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
Admin (browser) ──> kb-admin ──writes──> guides folder ; scan request row ──> PostgreSQL
                                              │
User guide PDFs ──> kb-guide-ingestor ──┐
(folder, read-only)                       ├──> kb_core (mask, chunk, describe images, embed, upsert, search) ──> PostgreSQL + pgvector
Freshdesk (GET only) ─> kb-ticket-ingestor┘                │                                                        ▲
                                                           └── masked text only ──> OpenAI API                      │
                                                                                     Reply service (later) ── search()
```

Only `kb_core` talks to OpenAI, and only with masked ticket text. One Docker image, three app
containers with different commands (`kb-guide-ingestor`, `kb-ticket-ingestor`, `kb-admin`).
`kb-admin` never calls OpenAI or Freshdesk and never receives their keys.

## 4. Guide ingestion service (`kb-guide-ingestor`)

### 4.1 Folder scan and change detection
Each run (daily via scheduler, or `scan` on demand):
1. List every `*.pdf` directly in `GUIDES_DIR` and in its first-level subfolders (one folder per module),
   compute SHA-256.
2. New file → ingest. 3. Same name, new hash → ingest as new version, then in ONE transaction make it
   active and mark the old version + chunks inactive. 4. File removed → mark document + chunks inactive.
5. Unchanged → skip, no API calls.
- Module code: regex **search** `GUIDE_FILE_PATTERN` on the file name — default
  `^(?:HBS-HRM|HRM-HBS)[-–](?P<module>[A-Za-z]+)(?:[-–](?P<country>PHIL|IDN|SL)\b)?` (hyphen or en dash);
  the code is upper-cased (`HRM-HBS-MobileApp-QuickGuide.pdf` → `MOBILEAPP`). No match → skip and report;
  never guess. Module name = the guide's folder name; for a country variant the folder's ` - <Country>`
  suffix is dropped (`Payroll - Philippines` → `Payroll`) and a variant never overwrites the base module's
  name. The country goes into the document metadata (`country`). The scan inserts or updates `modules` rows.
- Only `GUIDES_DIR` and its first-level subfolders are listed; deeper folders and `_removed/` are never
  scanned. Two guides with the same file name are an error (the file name is the document `source_id`).
- A file whose name has only inactive versions (e.g. removed, then uploaded again) is ingested as the next
  version number (`max(version) + 1`), never reusing a number.
- Scans never overlap: every scan holds a Postgres session advisory lock (one fixed key) for its whole run.
  Scheduled and CLI scans wait for the lock; the request-poll job skips its turn while it is held.
- Each file is read into memory once; its SHA-256 and the parse use the same bytes, so a file replaced
  during a scan is simply picked up by the next scan.
- (Deferred with §4.7.) Scan requests from `kb-admin`: `serve` polls `guide_scan_requests` every
  `GUIDE_REQUEST_POLL_SECONDS` (30). If any are `pending`, it takes the lock, marks all pending requests
  `running`, runs one normal scan, then marks them `done` (with `run_id`) or `failed` (with the error).
  Requests that arrive during a scan wait for the next poll. On startup, requests left `running` by a crash
  return to `pending`.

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
`HBS-HRM-ABS-UGD.pdf` (Absence), the copy in `data/user-guides` (document V 2.5.1, cover "Version 10"):
148 pages, Word-generated, no PDF bookmarks. Printed Table of Contents from p. 3 (a number line, then a
title line with dot leaders), followed by the list of figures. Running header: underscore rule lines and
the doc code `HRM-HBS-ABS-UGD`; footer: rule, doc code and `Page N of 148`. Numbered headings such as
`2.4.5 Disciplinary Module` (pymupdf4llm marks them `#` or `##` inconsistently — use the number, confirmed
by the TOC). Chapter 7 "Leave Entitlement Parameters" table from p. 136 (Parameter Name | Description |
Result | If Null Value). Appendix A "8.1 Error and Information Messages" pp. 143–146 (Page | Message; an
empty Page cell continues the previous screen; messages wrap inside a cell). The revision history is the
final "Change Control" table (Version | Date | Description | Author — staff names; skipped). 23 unique
large images (≥ 300×150) and 89 small ones. Measured in Phase 2 (pipeline with FakeAI, so image texts are
short): 81 printed TOC entries. 117 numbered sections: 81 confirmed by the TOC, 36 at deeper levels.
25 are heading-only and dropped, so 92 remain; 15 of them are over 800 tokens. Their bodies hold 46,516
tokens after the table clean-up (68,588 before). 145 chunks: 112 `section`, 23 `table_rows` (22 in
Chapter 7, 4 columns after the collapse; 1 in 2.2) and 10 `error_messages` (one per screen of 8.1,
77 message lines). 52,335 `embed_text` tokens; the largest chunk has 799. 142 raster instances: 122
instances of the 112 embedded images and 20 instances of inline images. Inline instances are hashed one
by one, so there are 132 distinct images: 22 screenshots, 104 icons, 6 decorative. 126 are shown in
chunks (136 chunk-image links). 1 document link (`HBS-HRM-SOL`). The converter places every raster
(`unplaced_images` = 0).
Across all 50 guides: 2,166 pages; 49 have a printed Table of Contents; `HRM-HBS-MobileApp-QuickGuide.pdf`
has none and uses unnumbered headings. Measured in Phase 2 with FakeAI (final fix wave, 11 Oct 2026):
1,768 chunks: 1,666 `section`, 72 `table_rows` and 30 `error_messages` (16 guides have an
error-message section, decisions 49 and 63); 653,842 `embed_text` tokens; 1,308 distinct images to
describe (1,181 icons, 127 screenshots).
Tolerate ±10% on counts in tests.

### 4.7 Guide admin UI (`kb-admin`)

> **Later improvement** (decision 77). The account, password, lockout, session and CSRF rules below are
> reused by the Phase 4b logins of the review portal; the guide pages wait.

A small server-rendered web app (FastAPI + Jinja2, plain HTML forms, no JavaScript required) for a few
staff on the office network / VPN. It serves HTTP; the company reverse proxy in front of it provides HTTPS.

**Container.** Same image, command `python -m admin_ui serve` (uvicorn, port 8080), published on
`${ADMIN_UI_BIND}:${ADMIN_UI_PORT}`. Mounts `GUIDES_DIR` read-write (the only container that may write
it). Receives only `DATABASE_URL`, `GUIDES_DIR`, `GUIDE_FILE_PATTERN`, `TZ`, `LOG_LEVEL` and the
`ADMIN_*` / `ADMIN_UI_*` keys through an explicit `environment:` list — never `OPENAI_API_KEY` or
`FRESHDESK_API_KEY`. It must start without those keys. It never runs a scan itself.

**Accounts and roles.**
| Account | Username | Can do |
| --- | --- | --- |
| `Admin` (exactly one) | `Admin` (stored as `admin`; login is case-insensitive) | Everything: upload, replace, remove guides; *Scan now*; create, disable, enable users and reset their passwords; read the audit log |
| Email users (viewer) | Official email on a domain in `ADMIN_UI_ALLOWED_DOMAINS` (`peopleshr.com`, `hsenidbiz.com`), stored lowercase | View the guide list, ingest status and recent scan runs only |

- On start, if no admin row exists, create `Admin` with the password from `ADMIN_DEFAULT_PASSWORD`
  (`.env.example`: `admin123`) and `must_change_password = true`. Never overwrite an existing admin. If no
  admin exists and the key is empty, fail to start with a clear message.
- `python -m admin_ui reset-admin-password` (run on the server) sets a random temporary password, prints
  it once and forces a change at next login. `Admin` cannot be disabled or demoted.
- Email users are created only by `Admin`. The app generates a random temporary password and shows it
  to `Admin` once (no mail server); the user must change it at first login. `Admin` can disable,
  re-enable, or reset a user. Users are never deleted; disabling ends their sessions immediately.

**Login and sessions.**
- Passwords stored as argon2id hashes. One generic error for any failed login ("Invalid username or
  password"). After `ADMIN_UI_LOCKOUT_ATTEMPTS` (5) failures the account locks for
  `ADMIN_UI_LOCKOUT_MINUTES` (15). Every failed login is audited with the client IP.
- New passwords: at least 12 characters; not equal to the username, the current password, or
  `ADMIN_DEFAULT_PASSWORD`. While `must_change_password` is set, every page redirects to *Change password*.
- Sessions are server-side: a random 32-byte token in cookie `kb_admin_session` (HttpOnly,
  `SameSite=Strict`, `Secure` unless `ADMIN_UI_SECURE_COOKIES=false` for local HTTP development); the DB
  stores only the token's SHA-256. Sessions end after `ADMIN_UI_SESSION_IDLE_MINUTES` (60) idle or
  `ADMIN_UI_SESSION_MAX_HOURS` (12) in total; logged-out and expired sessions are deleted (they are not KB rows).
- Every form carries a per-session CSRF token; every POST checks it.
- Permissions are checked on the server for every route (not only by hiding buttons). A viewer calling
  an admin route gets 403, and it is audited as `forbidden`.
- Response headers: strict Content-Security-Policy (`default-src 'self'`), `X-Frame-Options: DENY`,
  `Cache-Control: no-store`. uvicorn trusts `X-Forwarded-*` only from `ADMIN_UI_TRUSTED_PROXIES`.

**Upload / replace (Admin).**
1. Checks, all before anything is written: the original file name is reduced to its base name; it must
   contain only `A–Z a–z 0–9 . _ -` and space, be at most 200 characters, end in `.pdf` (any case; saved
   as lowercase `.pdf`) and match `GUIDE_FILE_PATTERN` (regex search; no match → rejected, never guessed);
   the content must start with `%PDF-`; size at most `ADMIN_UI_MAX_UPLOAD_MB` (100). An unknown module
   code is accepted with a warning that it will be added with name = code (§4.1).
2. Write to `GUIDES_DIR/.incoming-<uuid>.part`, then rename to `<name>.pdf` in one step (same filesystem).
   The scan lists only `*.pdf`, so it never sees a half-written file.
3. *Upload* refuses a name that already exists in `GUIDES_DIR` ("already exists — use Replace").
   *Replace* is an action on that guide's row: the form shows the current version, requires a "replace
   version N" confirmation tick in the same submit (no file is held between steps), and requires the
   uploaded file name to equal the guide's name. Identical SHA-256 → refused ("no change"). Otherwise the
   old file is moved to `GUIDES_DIR/_removed/<UTC yyyymmddTHHMMSSZ>__<name>.pdf` before the rename.
4. Insert a `guide_scan_requests` row (`upload` or `replace`, status `pending`). The ingestor's next scan
   indexes it (new file → version 1; replaced file → next version, swapped atomically).

**Remove (Admin).** Move the PDF to `GUIDES_DIR/_removed/<UTC timestamp>__<name>.pdf` (never delete it)
and insert a `remove` request. The scan sees the file is gone and marks the document and its chunks
inactive (`file_removed`).

**Scan now (Admin).** Inserts a `manual` request, for files copied into the folder by hand.

**Pages.**
- *Login*, *Change password*.
- *Guides* (everyone): one row per guide — file name, module code and name, active version, status,
  last indexed, active chunk count, last outcome. A banner while a request is pending or running, with a
  30-second meta refresh during that time. The last 10 guide scan runs with counts and errors. `Admin` also
  sees *Upload*, *Replace*, *Remove* and *Scan now*.
- *Users* (Admin): list, create, disable / enable, reset password.
- *Audit log* (Admin): newest first, paged.

**Errors.** A rejected upload writes nothing, shows the reason and is audited (`upload_rejected`). A write
failure removes the temporary file and creates no request. A failed scan marks its requests `failed` and
the page shows the run's error. Database unavailable → 503 page.

**Audit actions** (`admin_audit.action`): `login`, `login_failed`, `logout`, `password_change`, `upload`,
`upload_rejected`, `replace`, `remove`, `scan_now`, `user_create`, `user_disable`, `user_enable`,
`password_reset`, `forbidden`.

## 5. Ticket ingestion service (`kb-ticket-ingestor`)

### 5.1 When it runs
| Mode | When | Behaviour |
| --- | --- | --- |
| One-time load | Once, on demand (Phase 5) | Closed (5) tickets whose `stats.closed_at` falls in the last 12 months (Asia/Colombo), loaded month by month, oldest first. Resumable: a month is marked complete only when it finishes. |
| Monthly sync | 1st of month, 02:00 Asia/Colombo | Window = the previous calendar month, 00:00 on the 1st to the end of its last day, Asia/Colombo (convert to UTC for the API). List tickets with `updated_since` = window start, `include=stats`, `order_by=updated_at`, `order_type=asc`, `per_page=100`, paging to the end. Keep status 5 whose `stats.closed_at` is inside the window. |
| Catch-up | Automatic | `sync_state('freshdesk_monthly').cursor.last_completed_month`; the next run processes every missed month in order. A month is marked complete only when it finishes. |
| One month on demand | `sync --month YYYY-MM` | Re-runs that month (idempotent). |
| Monthly clean-up | 1st of month, 03:00 | Mark tickets with `closed_at < current_date - TICKET_MAX_AGE_YEARS years` inactive (`status_reason='age_limit'`). Never delete. |

Also in each monthly run: tickets updated in the window that already exist in the KB but are no longer
Closed (reopened), deleted, or spam → mark inactive.

### 5.2 Freshdesk client
- **GET only.** The class implements no POST/PUT/PATCH/DELETE; a unit test fails if one appears.
  The reply assistant's own client is the single exception: it posts an approved draft as a
  private note (`POST /tickets/{id}/notes`, `private: true`) from the Approve action only (decision 76).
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
   that company's other contacts. Exact, whole words; a multi-word value ignores case, a single word
   (a one-word value or a word of a requester's or agent's name) matches as written, Capitalised and
   ALL-CAPS, and in lower case only when the language model has no vector for it, so "May" masks
   "May" but not "may"; a word of their name on the short hand-kept list of everyday words that are
   also given names (`everyday_names.txt`: May, Mark, Will, Grace, ...) counts on its own only after
   a greeting or a title; other contacts match by their full name only (decisions 71, 75).
2. **Patterns, common to every country**: emails; phone numbers in any format (with a country code or
   the trunk 0 and 9 digits or more, or 7 digits or more after a phone label such as "Tel:" or
   "Mobile", decision 70); ID-like codes mixing letters and digits (e.g. `A123456`, `123456789V`);
   employee numbers after an employee label (decision 69); money; dates of birth. A value on the line
   under its label ("Basic Salary" over "85000", "Tel" over "712 3456") counts too. Tables pasted into a
   ticket are read cell by cell under their headers, and an HTML body is made plain text before any
   layer runs (decision 75).
   Country-specific formats (table below) are deferred — see the note under the table.
3. **Per-client patterns**: optional regex per company for employee numbers (config table/file).
4. **Name detection**: Presidio Analyzer + spaCy `en_core_web_lg`.
5. **Catch-all**: any run of ≥ 8 digits not on the allow-list.

Placeholders numbered and consistent within one ticket: `<PERSON_1>`, `<EMAIL_1>`, `<PHONE_1>`,
`<NATIONAL_ID_1>`, `<EMPLOYEE_ID_1>`, `<AMOUNT_1>`, `<COMPANY_1>`, `<DOB_1>`, `<NUMBER_1>`.
The mapping is never stored, logged or sent; a `MaskSession` keeps it in memory for the length of one
ticket only, so a draft reply can be unmasked locally (decision 67).

**Allow-list** (never masked): PeoplesHR module names, screen names and field labels — built automatically
from guide headings and bold UI terms, plus a hand-kept `allowlist.txt`. A one-word guide term is weaker
for names, since such words are also given names: it never exempts a known value or cuts the middle of a
name, but a product word the name layer takes alone or at a name's edge stays readable, unless it is a
word of a name the ticket already holds, an everyday given name at the edge of a longer name
("Grace Wickramasinghe"), or a word right after a greeting, a title or a closing ("Hi Mark,")
(decision 66, final re-review NB-1, fresh final review I-4).

| Country | Phone | Formats |
| --- | --- | --- |
| Sri Lanka | +94 | NIC old (9 digits + V/X), new (12 digits); EPF/ETF numbers |
| Bangladesh | +880 | NID (10, 13 or 17 digits); TIN |
| Brunei | +673 | Smart ID / IC (e.g. `01-234567`) |
| Philippines | +63 | PhilSys; TIN; SSS; PhilHealth; Pag-IBIG |
| Indonesia | +62 | NIK (16 digits); NPWP; BPJS numbers |
| Maldives | +960 | National ID (`A` + 6 digits) |

**Deferred (owner, 9 Oct 2026):** the country-specific formats in this table are not built in Phase 3. They
will be added only when the owner asks for them as an improvement. Until then the common patterns (layer 2)
and the ≥ 8-digit catch-all (layer 5) are the only protection; identifiers written with separators (e.g. Brunei
IC `01-234567`, SSS/TIN/Pag-IBIG, NPWP) must be caught by the common ID/phone patterns — Phase 3 includes them
as must-mask tests.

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

### Migration 0002 — guide admin UI (§4.7)
Migration 0001 stays exactly as above; the admin tables are a separate migration.

```sql
CREATE TABLE app_users (
  id                   bigserial PRIMARY KEY,
  username             text NOT NULL UNIQUE CHECK (username = lower(username)),
  password_hash        text NOT NULL,          -- argon2id
  role                 text NOT NULL CHECK (role IN ('admin','viewer')),
  is_active            boolean NOT NULL DEFAULT true,
  must_change_password boolean NOT NULL DEFAULT true,
  failed_logins        int  NOT NULL DEFAULT 0,
  locked_until         timestamptz,
  created_by           bigint REFERENCES app_users(id),
  created_at           timestamptz NOT NULL DEFAULT now(),
  last_login_at        timestamptz,
  -- exactly one admin, named 'admin'; every viewer is an email address
  CHECK ((role = 'admin'  AND username = 'admin')
      OR (role = 'viewer' AND username ~ '^[^@\s]+@[^@\s]+$'))
);

CREATE TABLE app_sessions (
  token_hash   text PRIMARY KEY,               -- SHA-256 of the cookie token
  user_id      bigint NOT NULL REFERENCES app_users(id),
  csrf_token   text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL            -- created_at + ADMIN_UI_SESSION_MAX_HOURS
);

CREATE TABLE guide_scan_requests (
  id            bigserial PRIMARY KEY,
  requested_at  timestamptz NOT NULL DEFAULT now(),
  requested_by  bigint NOT NULL REFERENCES app_users(id),
  action        text NOT NULL CHECK (action IN ('upload','replace','remove','manual')),
  file_name     text,                          -- NULL for 'manual'
  status        text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','running','done','failed')),
  run_id        bigint REFERENCES ingestion_runs(id),
  error         text,
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX guide_scan_requests_pending ON guide_scan_requests (requested_at) WHERE status = 'pending';

CREATE TABLE admin_audit (
  id         bigserial PRIMARY KEY,
  at         timestamptz NOT NULL DEFAULT now(),
  username   text,                             -- as entered (failed logins may name no real user)
  action     text NOT NULL,                    -- see §4.7 "Audit actions"
  target     text,                             -- file name or affected username
  detail     jsonb NOT NULL DEFAULT '{}',
  client_ip  inet
);
```

## 8. Search (`kb_core.search`)

```python
def search(ticket_text: str, company_id: int | None, module_code: str | None,
           k_guides: int = 5, k_tickets: int = 5) -> SearchResult: ...
```
Returns two lists (guides, tickets). Each hit: chunk id, document source_id (ticket ID for tickets),
heading_path / title, content, score, image refs, closed_at (tickets).

1. Mask `ticket_text`, embed it.
2. Per source: vector top 30 (cosine) + full-text top 30; only `is_active`. Full-text: parse the masked
   text with `websearch_to_tsquery('english', …)`, then join its terms with OR instead of AND (any word may
   match — a whole ticket as an all-words query would almost never match), ranked by `ts_rank_cd`.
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

Verify model names against the OpenAI API at startup (`models.retrieve`) and fail with a clear message. On an Azure OpenAI / AI Foundry endpoint the model settings are deployment names, and each is
verified with one tiny request instead (decision 64).

`.env` keys (provide `.env.example`):
```
POSTGRES_PASSWORD=
DATABASE_URL=postgresql://kb:${POSTGRES_PASSWORD}@localhost:5432/kb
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
GUIDES_DIR=./data/user-guides
IMAGES_DIR=./data/images
GUIDE_FILE_PATTERN=^(?:HBS-HRM|HRM-HBS)[-–](?P<module>[A-Za-z]+)(?:[-–](?P<country>PHIL|IDN|SL)\b)?
MAX_CHUNK_TOKENS=800
TZ=Asia/Colombo
DAILY_SYNC_TIME=02:00
GUIDE_SCAN_TIME=01:30
CLEANUP_DAY_OF_MONTH=1
LOG_LEVEL=INFO
GUIDE_REQUEST_POLL_SECONDS=30
MASKING_CLIENT_PATTERNS_FILE=   # optional JSON file {"<company id>": ["<regex>"]}: employee-number patterns, layer 3

# Guide admin UI (kb-admin) — §4.7
ADMIN_UI_BIND=127.0.0.1          # set to the address the company reverse proxy reaches
ADMIN_UI_PORT=8080
ADMIN_DEFAULT_PASSWORD=admin123  # used only to create the Admin account; changed at first login
ADMIN_UI_ALLOWED_DOMAINS=peopleshr.com,hsenidbiz.com
ADMIN_UI_MAX_UPLOAD_MB=100
ADMIN_UI_SECURE_COOKIES=true     # false only for local HTTP development
ADMIN_UI_SESSION_IDLE_MINUTES=60
ADMIN_UI_SESSION_MAX_HOURS=12
ADMIN_UI_LOCKOUT_ATTEMPTS=5
ADMIN_UI_LOCKOUT_MINUTES=15
ADMIN_UI_TRUSTED_PROXIES=        # comma-separated reverse-proxy IPs trusted for X-Forwarded-*

# Reply assistant (management demo; decision 76)
DRAFT_MODEL=                     # deployment name of the drafting model; no default
DRAFT_PRICE_INPUT_PER_MTOK=      # USD per million input tokens; no default
DRAFT_PRICE_OUTPUT_PER_MTOK=     # USD per million output tokens; no default
REPLY_UI_PORT=8090
REPLY_COMPANIES=Freshdesk Auto Response   # exact Freshdesk company names offered on the page
REPLY_DATA_DIR=./data/reply_assistant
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
├── admin_ui/        __main__.py cli.py app.py auth.py users.py guides.py audit.py templates/ static/
├── scripts/                  # fresh-database setup: role, database, extensions, empty tables
├── migrations/               # Alembic
└── tests/ unit/ integration/ fixtures/ eval/
```

Delivery 1: the services run natively (`uv run python -m guide_ingestor scan | serve`) against the machine's
PostgreSQL. A fresh database is created by `scripts/` (the `kb` role, the `kb` database, the `vector` and
`pgcrypto` extensions and every table of migration 0001, no data), which also stamps Alembic at `0001` so
later migrations apply with `uv run alembic upgrade head`. Compose's `postgres` service (port
127.0.0.1:5433) is only the throwaway database for integration tests. The app services below stay defined
for a later containerised deployment.

Compose services: `postgres` (`pgvector/pgvector:pg17`, healthcheck, port bound to 127.0.0.1),
`migrate` (`alembic upgrade head`, runs once), `kb-guide-ingestor` (`python -m guide_ingestor serve`,
guides folder mounted `:ro`, images volume), `kb-ticket-ingestor` (`python -m ticket_ingestor serve`),
`kb-admin` (`python -m admin_ui serve`, guides folder mounted read-write, port
`${ADMIN_UI_BIND}:${ADMIN_UI_PORT}:8080`, explicit `environment:` list without OpenAI/Freshdesk keys — §4.7).
All three use the same image and depend on `migrate` completing. Scheduling inside `serve` with
APScheduler (timezone Asia/Colombo).

CLI (Typer):
- `guide_ingestor serve | scan | search "<text>" [--company ID] [--module ABS]`
- `ticket_ingestor serve | sync [--date YYYY-MM-DD] | ticket <id> [--dry-run] | cleanup | backfill` (stub)
- `admin_ui serve | reset-admin-password` (deferred with §4.7)
- `--dry-run` prints cleaned, masked text and the distilled JSON without writing to the DB.

## 11. Testing

- Unit: masking patterns (positives + near-misses), chunking rules, RRF, version swap, Freshdesk client
  is GET-only, date-window maths (Asia/Colombo ↔ UTC), hash ignores status/tag changes.
- Integration (real Postgres via the compose service or testcontainers; OpenAI faked): guide scan of the
  sample PDF with the measured counts; ticket sync with recorded Freshdesk JSON fixtures covering new,
  unchanged, changed, reopened, merged, spam, private-note-only, >5-year-old.
- Synthetic leak test: tickets full of fake names/IDs/salaries; fail if any value survives masking.
- Admin UI unit: upload checks with near-misses (`../x.pdf`, `HBS-HRM-ABS-UGD.pdf.exe`, a `.pdf` that is
  not a PDF, oversize, no pattern match), username / domain / single-admin rules, password policy, lockout
  timing, missing or wrong CSRF token, and a test that walks **every** admin route and asserts a viewer
  gets 403 (so a new route cannot skip the check).
- Admin UI integration (real Postgres, temporary guides folder, fake parser + fake AI): Admin seeded and
  forced to change password; upload lands atomically and creates a pending request; replace moves the old
  file to `_removed/`; remove; identical re-upload refused; the ingestor poll picks up requests and marks
  them `done` with correct document versions; the advisory lock prevents overlapping scans; a disabled
  user's session is rejected; `kb-admin` starts without OpenAI/Freshdesk keys.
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
- Reverse proxy for `kb-admin`: its address (sets `ADMIN_UI_BIND` and `ADMIN_UI_TRUSTED_PROXIES`) before go-live.
