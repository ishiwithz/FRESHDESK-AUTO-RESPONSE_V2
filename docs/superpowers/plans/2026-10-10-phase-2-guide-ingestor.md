# Phase 2 — Guide Ingestor (Delivery 1, part A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** All 50 PeoplesHR guides in `data/user-guides/` are parsed, chunked by numbered section, given image descriptions, embedded and stored once in the machine's PostgreSQL 18, with `scripts/` able to create that database fresh.

**Architecture:** `scripts/` creates the role, database, extensions and empty tables (Alembic stamped `0001`). `guide_ingestor` turns each PDF into a parser-neutral `ParsedDocument` (pymupdf4llm behind `PdfParser`), then — in pure, separately tested steps — cleans pages, reads the printed table of contents, builds sections, handles special tables, resolves images and publishes one document version per guide through `kb_core.store`. `scan` discovers guides (root + first-level module folders), skips unchanged files by SHA-256 and runs natively with `uv run`.

**Tech Stack:** Python 3.12 · pymupdf + pymupdf4llm 1.28 · tiktoken `cl100k_base` · psycopg 3 · PostgreSQL 18 + pgvector 0.8.7 (host) / `pgvector/pgvector:pg17` (tests) · PowerShell + psql for setup · pytest · ruff · mypy strict.

**Spec:** `docs/design.md` §2, §4.1–4.6, §7, §9, §10 (amended 10 Oct 2026 for Delivery 1). Decisions: `docs/decisions.md` (9, 10, 22, 23, 25, 28, 35–40). Rules: `CLAUDE.md`. Phase scope: `docs/build-phases.md` Phase 2.

## Global Constraints

- **Rule 6:** never delete KB rows; a removed guide's document and chunks become inactive with `status_reason='file_removed'`.
- **Guides are not ticket text:** guide text and screenshots go to OpenAI unmasked (decision 6) through `embed_texts` / `describe_image`; never `embed_masked`/`distill`.
- Spec §4.3: one numbered section = one chunk; never merge sibling sections (decision 9); `embed_text` = heading path + content; heading-only sections are not chunks; sections over `MAX_CHUNK_TOKENS` (800, tiktoken `cl100k_base`) split at numbered steps or bold sub-headings, never inside a step; **no chunk's `embed_text` exceeds 800 tokens**.
- Heading path format (spec §4.3): `PeoplesHR > <module name> > <n title> > <n.n title> …`, e.g. `PeoplesHR > Absence Management > 3.3 Application > 3.3.1 Leave Application`.
- Spec §4.2: strip running header/footer (underscore rule lines, the doc code line such as `HRM-HBS-ABS-UGD`, `Page N of M`, `External | Confidential`); skip cover, copyright page, "Your Feedback", table of contents, list of figures and the revision history ("Change Control"); keep document version (`V 2.5.1`) and product version (cover `Version 10`) as document metadata. **No chunk may contain revision-history rows or the staff names in them.**
- Spec §4.4: Appendix "Error and Information Messages" (Page | Message) → one `error_messages` chunk per screen, one message per line, no table pipes; large parameter tables → `table_rows` chunks of row groups each repeating the header; NOTE boxes stay inline in their section.
- Spec §4.5: screenshot = image ≥ 300×150 px → `[Screenshot: <description>]`; icon = smaller → `[<label> icon]`; decorative skipped; descriptions cached in `kb_images` by image SHA-256; files saved as `IMAGES_DIR/<hash>.png`; links in `kb_chunk_images`.
- Module/naming rule (decision 38, spec §4.1): `GUIDE_FILE_PATTERN` default `^(?:HBS-HRM|HRM-HBS)[-–](?P<module>[A-Za-z]+)(?:[-–](?P<country>PHIL|IDN|SL)\b)?`; code upper-cased; country in document `metadata.country`; module name = folder name (country variants drop ` - <Country>` and never overwrite the base name); `source_id` = file name; duplicate file names are an error.
- Connections in services: `connect(autocommit=True)` (decision 23). Scans hold a session advisory lock with one fixed key for the whole run; a second scan waits.
- `kb_chunks.embedding_model` = `ai.embedding_model_id`; a guide whose active chunks have a different `embedding_model` is re-ingested even if its hash is unchanged.
- No OpenAI or network calls in tests (FakeAI, `tests/support/fake_ai.py`). Tests that read the real guides skip when `data/user-guides` lacks them (guides are git-ignored) and are marked `realguides`; they never copy guide text into the repo.
- Lint gate: `uv run --offline ruff check . && uv run --offline ruff format --check . && uv run --offline mypy kb_core guide_ingestor ticket_ingestor admin_ui`. Tests: `uv run --offline pytest -q` (unit), `uv run --offline pytest -q tests/integration` (test DB 127.0.0.1:5433), `uv run --offline pytest -q -m realguides tests/integration` (local guides).
- Docker: only Compose project `peopleshr-kb`; never `down -v` or prune. The `docker` CLI path: `C:\Users\ishankaw\AppData\Local\Programs\DockerDesktop\resources\bin`. Do not touch the machine's PostgreSQL except in Task 11.
- One commit per task, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; never commit `.env`, `.superpowers/`, PDFs or images; do not push. Windows host; write files as UTF-8.

## Decisions this plan makes (spec is silent)

Task 1 appends these to `docs/decisions.md` as rows 41–47, dated 2026-10-10:
41. **Heading-only threshold:** a section whose own body (after removing image markers) is under 25 tokens is heading-only.
42. **Split fallback:** when an over-long section has no numbered steps or bold sub-headings, split at paragraph boundaries, then at sentence boundaries; every piece keeps the heading path.
43. **No printed TOC** (e.g. the Mobile App quick guide): every markdown heading starts a section; its level comes from the `#` count; there is no number.
44. **Decorative images:** any image on page 1, any image whose hash appears on ≥ 3 pages of the same guide, or any image under 16 px in width or height.
45. **Table chunking:** a markdown table whose section exceeds 800 tokens becomes `table_rows` chunks of up to 10 rows (fewer if 800 tokens is reached), each repeating the header row; the Page | Message table is always `error_messages`.
46. **Image context:** the vision model gets up to 600 characters of the surrounding section text; icon labels are 1–3 words.
47. **Scan failures:** one guide failing (parse error, AI error) is recorded as `failed` in `ingestion_items` and the scan continues; nothing of that guide is published; `scan` exits with code 1 when any guide failed.

## Review Focus

1. A PDF that cannot be opened (corrupt, encrypted, zero bytes) → that guide is `failed`, the other guides are still indexed (Task 8: `test_scan_isolates_failing_guide`).
2. OpenAI errors mid-guide (rate limit, timeout) → nothing of that guide is published, no half version; the next scan retries it (Task 8: `test_ai_failure_publishes_nothing`).
3. Running `scan` twice with no changes → the second run makes zero AI calls and reports every guide `unchanged` (Task 8: `test_rescan_unchanged_makes_no_ai_calls`).
4. Real file and folder names with en dashes, parentheses, `&` and spaces → parsed to the right module and country (Task 2: `test_real_guide_names`).
5. An over-long section with no numbered steps and no bold sub-headings → still split so no chunk exceeds 800 tokens (Task 5: `test_split_fallback_paragraphs_and_sentences`).

---

### Task 1: Native configuration and fresh-database scripts

**Files:**
- Create: `scripts/01_create_role_and_database.sql`, `scripts/02_extensions.sql`, `scripts/03_schema.sql`, `scripts/setup_database.ps1`, `scripts/README.md`
- Modify: `.env.example`, `kb_core/config.py`, `docker-compose.yml`, `docs/decisions.md`, `tests/unit/test_config.py`
- Test: `tests/unit/test_scripts.py`, `tests/integration/test_setup_scripts.py`

**Interfaces:**
- Produces: Settings defaults `guides_dir=Path("./data/user-guides")`, `images_dir=Path("./data/images")`, `guide_file_pattern` = the Global Constraints regex; the validator still requires the `module` group and allows an optional `country` group. `.env.example`: `DATABASE_URL=postgresql://kb:${POSTGRES_PASSWORD}@localhost:5432/kb`, the three paths/pattern above, and a comment above `POSTGRES_PASSWORD` saying it is also the `kb` role password on the machine's PostgreSQL (decision 39). Compose `x-app.environment` adds `GUIDES_DIR: /kb/user-guides` and `IMAGES_DIR: /kb/images` so containers keep their paths.
- Scripts:
  - `01_create_role_and_database.sql` (psql, run as the superuser on database `postgres`, variable `kb_password`): create role `kb` LOGIN with that password only if missing (`SELECT format('CREATE ROLE kb LOGIN PASSWORD %L', :'kb_password') WHERE NOT EXISTS (…) \gexec`), else `ALTER ROLE kb PASSWORD …`; create database `kb` OWNER `kb` ENCODING 'UTF8' TEMPLATE template0 if missing (same `\gexec` pattern). No literal password anywhere.
  - `02_extensions.sql` (superuser, database `kb`): `CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pgcrypto;`
  - `03_schema.sql` (role `kb`, database `kb`): the spec §7 first SQL block verbatim minus its two `CREATE EXTENSION` lines (they are in 02), then `CREATE TABLE alembic_version (version_num varchar(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)); INSERT INTO alembic_version VALUES ('0001');`. No `modules` seed (owner: no data; the scan fills `modules`).
  - `setup_database.ps1` params `-PsqlPath` (default `C:\Program Files\PostgreSQL\18\bin\psql.exe`), `-DbHost localhost`, `-Port 5432`, `-SuperUser postgres`, `-EnvFile` (default repo `.env`). Steps: read `POSTGRES_PASSWORD` from the env file (stop with a clear message if empty); check `SELECT 1 FROM pg_available_extensions WHERE name='vector'` and stop with the pgvector install steps from README if missing; stop if `to_regclass('public.kb_documents')` already exists in `kb` ("database already set up"); run 01 → 02 → 03 with `-v ON_ERROR_STOP=1` (psql prompts for the superuser password; the `kb` password is passed via the `PGPASSWORD` environment variable of the 03 call only); print next steps (`uv run python -m guide_ingestor scan`).
  - `README.md`: prerequisites (PostgreSQL 18, pgvector 0.8.7 build steps with VS Build Tools: `set "PGROOT=C:\Program Files\PostgreSQL\18"`, `git clone --branch v0.8.7 https://github.com/pgvector/pgvector.git`, `nmake /F Makefile.win`, `nmake /F Makefile.win install` from an admin "x64 Native Tools Command Prompt for VS 2022"), what each script does, how to run, how to verify, and that later schema changes use `uv run alembic upgrade head`.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_scripts.py`:
```python
def test_schema_script_is_migration_0001_without_extensions() -> None:
    script = norm(strip_sql_comments(read("scripts/03_schema.sql")))
    expected = norm(mod.SCHEMA_SQL.replace("CREATE EXTENSION IF NOT EXISTS vector;", "").replace("CREATE EXTENSION IF NOT EXISTS pgcrypto;", ""))
    assert script.startswith(expected)
    assert "INSERT INTO alembic_version VALUES ('0001');" in script
    assert "INSERT INTO modules" not in script

def test_role_script_uses_psql_variable_for_password() -> None:
    text = read("scripts/01_create_role_and_database.sql")
    assert ":'kb_password'" in text and "\\gexec" in text
    assert not re.search(r"PASSWORD\s+'[^']+'", text)

def test_extensions_script() -> None:
    text = read("scripts/02_extensions.sql")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in text and "CREATE EXTENSION IF NOT EXISTS pgcrypto" in text

def test_setup_script_stops_on_error_and_has_no_secrets() -> None:
    text = read("scripts/setup_database.ps1")
    assert "ON_ERROR_STOP=1" in text and "POSTGRES_PASSWORD" in text and "pg_available_extensions" in text
    assert "to_regclass" in text
```
(`mod` = migration 0001 module loaded as in `tests/unit/test_migration_sql.py`; `norm` collapses whitespace; `strip_sql_comments` drops `--` comments.)

`tests/integration/test_setup_scripts.py` (test server 127.0.0.1:5433, role `kb` is superuser there): create database `kb_scripts_test` (name guarded by `require_test_db_name`), execute 02 then 03 through psycopg (autocommit), then assert: the set of `(table, column, data_type)` in `information_schema.columns` and the set of index names in `pg_indexes` for schema `public` equal those of the Alembic-migrated `kb_test` (excluding `alembic_version` row data); `alembic_version.version_num == '0001'`; `modules` is empty. Drop the database at the end.

`tests/unit/test_config.py`: update `test_defaults_match_spec` (new paths and pattern), `test_env_example_loads` (`database_url == "postgresql://kb:@localhost:5432/kb"`), and add `test_guide_pattern_allows_country_group` (the default compiles with groups `module` and `country`).

- [ ] **Step 2: Run to see them fail** — `uv run --offline pytest -q tests/unit/test_scripts.py tests/unit/test_config.py` and `uv run --offline pytest -q tests/integration/test_setup_scripts.py` → FAIL (missing files / old defaults).
- [ ] **Step 3: Implement** per Interfaces; append decisions 41–47 (text above).
- [ ] **Step 4: Run tests** → pass; full unit + integration suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(scripts): fresh-database setup for the machine's PostgreSQL; native defaults`

---

### Task 2: Guide discovery, naming and modules

**Files:**
- Create: `guide_ingestor/naming.py`
- Modify: `kb_core/store.py`
- Test: `tests/unit/test_guide_naming.py`, `tests/integration/test_store_modules.py`

**Interfaces:**
- Produces in `guide_ingestor/naming.py`:
  - `@dataclass(frozen=True) class GuideFile`: `path: Path`, `source_id: str` (file name), `module_code: str`, `country: str | None`, `module_name: str`, `folder: str`
  - `class DuplicateGuideError(ValueError)`
  - `list_guide_paths(guides_dir: Path) -> list[Path]` — `*.pdf` (any case) directly in `guides_dir` and in its first-level subfolders, skipping folders named `_removed` or starting with `.`; sorted by path.
  - `parse_guide_file(path: Path, guides_dir: Path, pattern: re.Pattern[str]) -> GuideFile | None` — `pattern.search(path.stem)`; `None` when no match.
  - `module_name_for(folder: str, country: str | None) -> str` — folder name; for a country variant drop a trailing ` - <anything>`; a PDF directly in `guides_dir` uses the module code as name.
  - `discover_guides(guides_dir: Path, pattern: re.Pattern[str]) -> tuple[list[GuideFile], list[Path]]` — (guides, unmatched paths); raises `DuplicateGuideError` naming both paths when two guides share a file name.
- Produces in `kb_core/store.py`: `upsert_module(conn: Conn, code: str, name: str, *, overwrite_name: bool) -> None` — insert if missing; update the name only when `overwrite_name` (base guides overwrite, country variants do not).

- [ ] **Step 1: Write the failing tests**

`test_real_guide_names` (Review Focus 4) — parametrised over the 50 real `(folder, file name)` pairs listed by `find data/user-guides -name '*.pdf'` (file and folder names only; copy them into the test as literals) with the expected `(module_code, country, module_name)`, including:
```python
("Absence Management", "HBS-HRM-ABS-UGD.pdf", "ABS", None, "Absence Management"),
("Payroll - Philippines", "HBS-HRM-PAY-PHIL–UGD.pdf", "PAY", "PHIL", "Payroll"),
("Payroll - Sri Lanka", "HBS-HRM-PAY-SL–UGD.pdf", "PAY", "SL", "Payroll"),
("Payroll - Indonesia", "HBS-HRM-PAY-IDN-UGD.pdf", "PAY", "IDN", "Payroll"),
("Employee Information Manager - Philippines", "HBS-HRM-EIM-PHIL-UGD.pdf", "EIM", "PHIL", "Employee Information Manager"),
("Performance (360 Degree Feedback)", "HRM-HBS-PRF(360 Degree Feedback)-UGD.pdf", "PRF", None, "Performance (360 Degree Feedback)"),
("Mobile App", "HRM-HBS-MobileApp-QuickGuide.pdf", "MOBILEAPP", None, "Mobile App"),
("Self Service Human Resources - Widgets", "HBS-HRM-SHR-UGD(Widgets).pdf", "SHR", None, "Self Service Human Resources - Widgets"),
("Time & Attendance", "HBS-HRM-TNA-UGD.pdf", "TNA", None, "Time & Attendance"),
```
Other unit tests: `test_unmatched_name_returns_none` (`"Brochure.pdf"`); `test_list_skips_deeper_and_removed_folders` (tmp tree: root pdf, `A/x.pdf`, `A/B/deep.pdf`, `_removed/old.pdf`, `A/notes.txt` → root + `A/x.pdf` only; `X.PDF` upper-case included); `test_duplicate_file_names_raise` (same name in two folders → `DuplicateGuideError` mentioning both).

`tests/integration/test_store_modules.py`: `upsert_module` inserts; a variant (`overwrite_name=False`) does not change an existing name; a base guide (`True`) does.

- [ ] **Step 2: Run to see them fail** → import errors.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): discover guides in module folders and derive module codes`

---

### Task 3: `PdfParser` and the pymupdf4llm implementation

**Files:**
- Create: `guide_ingestor/pdf_parse.py`
- Test: `tests/unit/test_pdf_parse.py`, `tests/integration/test_pdf_parse_real.py` (marker `realguides`)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class PageImage`: `marker: str` (e.g. `[[IMG:12:3]]` = page 12, image 3), `png: bytes`, `width: int`, `height: int`
  - `@dataclass(frozen=True) class ParsedPage`: `number: int` (1-based), `markdown: str` (image links replaced by markers; pymupdf4llm "picture text" blocks `<!-- Start of picture text -->…<!-- End of picture text -->` removed), `text: str` (PyMuPDF plain text, used for the TOC), `images: tuple[PageImage, ...]`
  - `@dataclass(frozen=True) class ParsedDocument`: `pages: tuple[ParsedPage, ...]`
  - `class PdfParseError(ValueError)`
  - `class PdfParser(Protocol)`: `def parse(self, data: bytes, name: str) -> ParsedDocument: ...`
  - `class PyMuPdf4LlmParser`: opens `pymupdf.open(stream=data, filetype="pdf")`; calls `pymupdf4llm.to_markdown(doc, page_chunks=True, write_images=True, image_path=<temp dir>, image_format="png", image_size_limit=0, show_progress=False)`; reads each written PNG (dimensions from the PNG header or `pymupdf.Pixmap`), replaces its `![](path)` link with the marker; deletes the temp dir. Corrupt, empty or encrypted input → `PdfParseError` (message names the guide, not its content). Vector drawings (flowcharts, spec §4.5: ignored for now) produce no marker: pass pymupdf4llm's option to ignore graphics if the installed version has one; otherwise drop any written image whose rectangle does not overlap an embedded raster image of that page (`page.get_image_info()`). Add `realguides` to `[tool.pytest.ini_options] markers` in `pyproject.toml`.
  - Chunking code must consume only `ParsedDocument` (Docling can replace the parser with one new class).

- [ ] **Step 1: Write the failing tests**
  - Unit (synthetic PDF built in the test with PyMuPDF: page 1 text "1 Overview" in a larger bold font + a paragraph, page 2 a paragraph and an inserted 400×200 PNG and a 20×20 PNG): `test_parse_returns_pages_markdown_and_markers` (2 pages; page 2 markdown contains two `[[IMG:2:` markers in reading order; `images` has the two sizes; no `![](` left); `test_picture_text_blocks_removed` (feed a markdown string with a picture-text block to the private clean-up helper, or assert none remain); `test_corrupt_pdf_raises` (`b"not a pdf"` and `b""` → `PdfParseError`).
  - Real (`realguides`, skip if the Absence guide is missing): 148 pages; page 34 has ≥ 3 markers; page 143 markdown contains `Error and Information Messages`; parser output contains no `![](`.
- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement** (inspect the installed pymupdf4llm 1.28 behaviour first; if an option name differs, use its equivalent and note it in the report).
- [ ] **Step 4: Run tests** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): PdfParser interface with a pymupdf4llm implementation`

---

### Task 4: Page cleaning, printed table of contents, body range and versions

**Files:**
- Create: `guide_ingestor/outline.py`
- Test: `tests/unit/test_outline.py`

**Interfaces:**
- Consumes: `ParsedDocument` (Task 3).
- Produces:
  - `clean_markdown(markdown: str, doc_code: str | None) -> str` — removes lines that are only underscores/whitespace, lines starting with the doc code (either `HRM-HBS-…` or `HBS-HRM-…` code of this guide) including `… Page N of M` footers, `Page N of M` alone, `External | Confidential`; collapses 3+ blank lines.
  - `doc_code_from_pages(doc: ParsedDocument) -> str | None` — the most common first non-rule line of pages 2–4 matching `^(?:HRM-HBS|HBS-HRM)-\S+`.
  - `@dataclass(frozen=True) class TocEntry`: `number: str`, `title: str`, `level: int` (number of dot-separated parts)
  - `parse_printed_toc(doc: ParsedDocument) -> list[TocEntry]` — from the plain text of pages headed `Table of Contents` (and the following pages until entries stop): a line that is only a section number (`^\d+(?:\.\d+)*\s*$`) followed by a title line ending in dot leaders and a page number; `Figure N:` lines (list of figures) are ignored.
  - `@dataclass(frozen=True) class BodyRange`: `first_page: int`, `last_page: int`, `cut_heading: str | None`
  - `find_body(doc: ParsedDocument, toc: list[TocEntry]) -> BodyRange` — first page after the TOC/figure pages whose cleaned markdown has a heading for `toc[0]`; without a TOC, the first page after the cover that has a markdown heading not in {`Your Feedback`, `Table of Contents`, `Contents`, `Copyright`}; ends before the heading `Change Control` (also `Revision History`, `Document History`, `Document Change History`, `Change History`, case-insensitive) if present, else the last page.
  - `document_versions(doc: ParsedDocument) -> dict[str, str]` — `{"document_version": "V 2.5.1", "product_version": "Version 10"}` from pages 1–2 (`\bV\s?\d+(?:\.\d+)+\b`, cover `\bVersion\s+\d+(?:\.\d+)*\b`); missing keys omitted.

- [ ] **Step 1: Write the failing tests** (synthetic `ParsedDocument` built in the test; no real guide text):
  - `test_clean_strips_header_footer`: markdown with `_____`, `HRM-HBS-XYZ-UGD`, `____ HRM-HBS-XYZ-UGD    Page 3 of 9`, `External | Confidential` and body lines → only body lines remain.
  - `test_parse_printed_toc`: page text `"Table of Contents\n1 \nOverview ......... 7\n2.1 \nSetup ....... 9\nFigure 1: Flow ..... 8\n"` → `[TocEntry("1", "Overview", 1), TocEntry("2.1", "Setup", 2)]`.
  - `test_find_body_skips_front_matter_and_change_control`: pages = cover, copyright, "Your Feedback", TOC, body page with `# **1 Overview**`, body page, page with `# **Change Control**` and a table with names → range covers only the two body pages and stops before `Change Control`.
  - `test_find_body_without_toc` (Mobile App style): first heading page after the cover.
  - `test_document_versions`.
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Run** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): clean pages, read the printed contents, find the body`

---

### Task 5: Sections, heading paths and splitting

**Files:**
- Create: `guide_ingestor/sections.py`
- Test: `tests/unit/test_sections.py`

**Interfaces:**
- Consumes: `clean_markdown`, `TocEntry`, `BodyRange` (Task 4); `kb_core.config.Settings.max_chunk_tokens`.
- Produces:
  - `count_tokens(text: str) -> int` (tiktoken `cl100k_base`, cached encoder)
  - `@dataclass(frozen=True) class Section`: `number: str | None`, `title: str`, `level: int`, `heading_path: str`, `body: str` (markdown with image markers), `page_from: int`, `page_to: int`
  - `build_sections(pages: Sequence[tuple[int, str]], toc: list[TocEntry], module_name: str) -> list[Section]` — input is (page number, cleaned markdown) for the body range; a heading is a markdown heading line (`#`… with optional `**`) whose leading number is in the TOC set (TOC present) or any markdown heading (no TOC, decision 43); text before the first heading belongs to no section and is dropped only if under 25 tokens, else kept as an "Overview" section of level 1; heading path built from ancestors (`PeoplesHR > {module_name} > {number title} > …`); heading-only sections (body < 25 tokens excluding markers, decision 41) are dropped but stay in descendants' paths; numbered list lines and bold-only lines inside a body are NOT headings.
  - `@dataclass(frozen=True) class Piece`: `section: Section`, `text: str`, `part: int`
  - `split_section(section: Section, max_tokens: int) -> list[Piece]` — whole section if `heading_path + "\n" + body` ≤ `max_tokens`; else split at numbered steps (`^\d+\.\s`) or bold sub-headings (`^\*\*[^*]+\*\*\s*$`), keeping steps whole and packing consecutive steps up to the limit; fallback paragraphs, then sentences (decision 42); a single step over the limit is split by sentences; every piece's `heading_path + "\n" + text` ≤ `max_tokens`.
  - `inline_note_tables(markdown: str) -> str` — single-cell tables (NOTE boxes) become plain paragraphs (`Note: …`).
  - `find_document_links(text: str) -> list[tuple[str, str]]` — `(target_code, link_text)` for `Refer to (?:the )?Document\s+((?:HBS-HRM|HRM-HBS)-[A-Z]+)` with the sentence as link text; deduplicated by code.

- [ ] **Step 1: Write the failing tests** (synthetic markdown):
  - `test_sections_follow_toc_numbers`: headings `# **2 Setup**`, `## **2.1 Leave Types**`, `# **2.1.1 Eligibility**` with bodies, a list line `1. Click Save`, and a bold line → three sections with levels 1/2/3 and path `PeoplesHR > Absence Management > 2 Setup > 2.1 Leave Types > 2.1.1 Eligibility`; the list and bold lines are not headings.
  - `test_heading_only_section_dropped_but_in_path`.
  - `test_heading_not_in_toc_is_text` (`# **9.9 Not in TOC**` stays inside the previous body).
  - `test_no_toc_uses_markdown_headings` (decision 43).
  - `test_split_at_numbered_steps_never_inside_a_step`: a 2,000-token body of 20 numbered steps → pieces ≤ 800 tokens (incl. heading path), each step entirely in one piece, every piece starts with the heading path in `embed_text` (via the caller convention `heading_path + "\n" + text`).
  - `test_split_fallback_paragraphs_and_sentences` (Review Focus 5): 2,000 tokens of plain sentences, no steps, no bold → every piece ≤ 800 tokens; no sentence cut mid-way.
  - `test_note_table_inlined`; `test_document_links`.
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Run** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): numbered sections with heading paths and token-aware splitting`

---

### Task 6: Special tables — error messages and large tables

**Files:**
- Create: `guide_ingestor/tables.py`
- Test: `tests/unit/test_tables.py`

**Interfaces:**
- Consumes: `Section`, `count_tokens` (Task 5).
- Produces:
  - `@dataclass(frozen=True) class TableChunk`: `chunk_type: Literal["error_messages", "table_rows"]`, `heading_path: str`, `text: str`, `screen: str | None`
  - `normalise_typography(text: str) -> str` — `’‘` → `'`, `“”` → `"`, `–—` → `-` (also used by search later).
  - `error_message_chunks(section: Section) -> list[TableChunk]` — for a markdown table with header `Page | Message` (bold or not): rows with an empty Page cell continue the previous screen; cells split on `<br>`; a fragment that does not end in `.`, `!`, `?` or `:` and is followed by a fragment starting with a lower-case letter is joined to it; one chunk per screen, `text = f"Screen: {screen}\n" + "\n".join(messages)` with typography normalised, no `|`; heading path = section path + ` > {screen}`.
  - `table_row_chunks(section: Section, max_tokens: int) -> list[TableChunk]` — when the section body is mostly one markdown table and the section exceeds `max_tokens`: groups of up to 10 rows, fewer if the limit is reached, each `text` = header row + separator + rows (decision 45).
  - `section_kind(section: Section, max_tokens: int) -> Literal["error_messages", "table_rows", "section"]`.

- [ ] **Step 1: Write the failing tests** (synthetic tables shaped like spec §4.6, invented messages):
  - `test_error_messages_one_chunk_per_screen`: three rows for `Apply Leave / Apply Bulk<br>Leave` (two with empty Page cells) and two for `Define Leave Types` → two chunks; screen names `Apply Leave / Apply Bulk Leave`, `Define Leave Types`; each message on its own line; a wrapped `Please select another to<br>continue.` becomes one line; no `|` in text.
  - `test_typography_normalised` (`can’t` → `can't`).
  - `test_large_table_split_with_header_repeated`: a 40-row parameter table over 800 tokens → chunks of ≤ 10 rows, each starting with the header row, each ≤ 800 tokens.
  - `test_small_table_stays_section`.
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Run** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): error-message and large-table chunks`

---

### Task 7: Images — classification, cache, descriptions and storage

**Files:**
- Create: `guide_ingestor/images.py`
- Modify: `kb_core/store.py`
- Test: `tests/unit/test_images.py`, `tests/integration/test_images_store.py`

**Interfaces:**
- Consumes: `PageImage` (Task 3), `AIClient.describe_image` (Phase 1), `publish_version` (Phase 1).
- Produces in `guide_ingestor/images.py`:
  - `type ImageKind = Literal["screenshot", "icon", "decorative"]`
  - `classify(image: PageImage, page_number: int, pages_with_hash: int) -> ImageKind` — decorative per decision 44; screenshot if `width >= 300 and height >= 150`; else icon.
  - `image_hash(png: bytes) -> str` (SHA-256 hex)
  - `@dataclass(frozen=True) class ResolvedImage`: `marker: str`, `image_hash: str`, `kind: ImageKind`, `replacement: str` (`[Screenshot: …]`, `[… icon]`, or `""` for decorative)
  - `resolve_images(conn: Conn, ai: AIClient, doc: ParsedDocument, contexts: Mapping[str, str], images_dir: Path, vision_model: str) -> dict[str, ResolvedImage]` — per unique hash: reuse `kb_images.description` when cached; otherwise screenshots → `ai.describe_image(png, f"Describe this PeoplesHR screen for a support agent. Nearby text: {context[:600]}")`, icons → `ai.describe_image(png, "Name this user-interface icon in 1-3 words.")`; save `images_dir/<hash>.png` if missing; `upsert_image(...)` before publishing; decorative images are recorded with kind `decorative`, no description, no AI call.
  - `apply_images(text: str, resolved: Mapping[str, ResolvedImage]) -> tuple[str, list[tuple[str, int]]]` — replaces markers, returns `(text, [(image_hash, position)])` where position = order in the text; decorative markers removed.
- Produces in `kb_core/store.py`:
  - `upsert_image(conn, image_hash: str, kind: str, description: str | None, file_path: str, model: str | None) -> None` (insert if missing)
  - `cached_image_description(conn, image_hash: str) -> str | None`
  - `publish_version(..., chunk_images: Mapping[int, Sequence[tuple[str, int]]] | None = None, links: Sequence[tuple[str, str | None]] = ())` — inside the same transaction, after chunks: `kb_chunk_images` rows for each chunk index, `kb_document_links` rows for the new document. Existing callers unchanged.

- [ ] **Step 1: Write the failing tests**
  - Unit: `test_classify` (400×200 screenshot, 40×20 icon, page-1 image decorative, hash on 3 pages decorative, 10×300 decorative); `test_apply_images_replaces_markers_in_order`.
  - Integration (FakeAI, temp `images_dir`): `test_resolve_describes_once_and_caches` (same PNG on two pages → one `describe_image` call, file written once, second guide reuses the cached description with zero AI calls); `test_publish_with_images_and_links_is_atomic` (chunk images + links stored with the version; a failing chunk insert leaves no `kb_chunk_images`/`kb_document_links` rows).
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Run** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): image classification, cached descriptions and atomic image links`

---

### Task 8: Guide pipeline, `scan` and `serve`

**Files:**
- Create: `guide_ingestor/pipeline.py`, `guide_ingestor/scan.py`
- Modify: `guide_ingestor/cli.py`, `kb_core/service.py`, `kb_core/store.py`
- Test: `tests/integration/test_scan.py`, `tests/unit/test_guide_cli.py`, `tests/unit/test_service.py`

**Interfaces:**
- Consumes: everything above; `start_run`, `finish_run`, `record_item`, `get_active`, `inactivate`, `publish_version` (Phase 1); `connect(autocommit=True)`.
- Produces:
  - `guide_ingestor/pipeline.py`: `build_guide_version(conn, ai: AIClient, parser: PdfParser, guide: GuideFile, data: bytes, settings: Settings) -> tuple[NewDocument, list[NewChunk], dict[int, list[tuple[str, int]]], list[tuple[str, str | None]]]` — parse → `doc_code_from_pages` → `clean_markdown` → TOC → body → `build_sections` → per section `section_kind` (error_messages / table_rows / split pieces) → `inline_note_tables` → images resolved and applied → `embed_text = heading_path + "\n" + text` (non-empty) → one `ai.embed_texts` call per guide (adapter batches) → chunks with `module_code`, page range, `metadata` (`section_number`); `NewDocument(source_type="guide", source_id=guide.source_id, title=<module name or cover title>, content_hash=sha256(data), module_code, metadata={"country", "folder", "document_version", "product_version", "file": relative path})`.
  - `guide_ingestor/scan.py`:
    - `SCAN_LOCK_KEY = 72_000_001`
    - `@dataclass class ScanSummary`: `indexed: int`, `unchanged: int`, `inactivated: int`, `skipped: int`, `failed: int`, `run_id: int`
    - `run_scan(conn, settings: Settings, ai: AIClient, parser: PdfParser) -> ScanSummary` — `pg_advisory_lock(SCAN_LOCK_KEY)` (released in `finally`); `start_run("guide", "scan")`; `discover_guides` (unmatched names → `record_item(..., "skipped", "name does not match GUIDE_FILE_PATTERN")`); per guide: read bytes once; unchanged when the active version's `content_hash` matches AND its chunks' `embedding_model == ai.embedding_model_id` → `unchanged`, no AI call; else `upsert_module` (base guides overwrite the name) → `build_guide_version` → `publish_version(... chunk_images, links)` → `indexed`; any exception for one guide → `failed` with a short reason (no guide text), continue (decision 47); active guides whose file is gone → `inactivate(..., "file_removed")` → `inactivated`; `finish_run` with the counts.
  - `cli.scan`: settings, `configure_logging`, `connect(autocommit=True)`, `get_ai_client(settings)`, `PyMuPdf4LlmParser()`, `run_scan`; prints `indexed=… unchanged=… inactivated=… skipped=… failed=… run_id=…`; exit code 1 if `failed > 0`.
  - `cli.build_scheduler`: job `guide_scan` calls the same scan; jobs get `misfire_grace_time=3600, coalesce=True`. `cli.serve`: `ai.verify_models(probe_vision=True)` before starting the scheduler (decision 28).
  - `kb_core/service.py`: the shutdown handler ignores a second signal when the scheduler is no longer running; `run_forever` logs `scheduler stopped` after `start()` returns.
  - `kb_core/store.py`: `active_embedding_models(conn, source_type: str, source_id: str) -> set[str]`; `finish_run` stats serialised with `default=str`.

- [ ] **Step 1: Write the failing tests** — integration with FakeAI and a `FakeParser` (returns a synthetic `ParsedDocument` per file name; raises `PdfParseError` for a file named `broken.pdf`) over a temp guides tree with two module folders:
  - `test_first_scan_indexes_guides` (two guides indexed; chunks have `module_code`, `heading_path`, `embedding_model == "fake-embedding@1024"`; `modules` rows with folder names; `ingestion_runs` row `succeeded` with counts).
  - `test_rescan_unchanged_makes_no_ai_calls` (Review Focus 3).
  - `test_changed_file_creates_version_2` and `test_removed_file_inactivates` (status `inactive`, reason `file_removed`, rows still present).
  - `test_model_change_reindexes` (FakeAI with a different `embedding_model_id`).
  - `test_scan_isolates_failing_guide` (Review Focus 1: `broken.pdf` → `failed`, others indexed, exit code 1 via the CLI runner).
  - `test_ai_failure_publishes_nothing` (Review Focus 2: FakeAI raising `AIRetryableError` on `embed_texts` for one guide → no document row for it; next scan with a healthy FakeAI indexes it as version 1).
  - `test_scans_do_not_overlap` (a second connection holding `pg_advisory_lock(SCAN_LOCK_KEY)` makes `run_scan` wait; released → completes).
  - `test_unmatched_name_skipped`.
  - Unit: `test_scheduler_jobs_have_misfire_and_coalesce`; `test_shutdown_handler_ignores_second_signal`; `test_run_forever_logs_stopped`.
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Run** → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): guide pipeline, change-detecting scan, scheduled serve`

---

### Task 9: `search` command output

**Files:**
- Modify: `guide_ingestor/cli.py`
- Create: `guide_ingestor/present.py`
- Test: `tests/unit/test_present.py`, `tests/unit/test_guide_cli.py`

**Interfaces:**
- Produces: `format_results(result: SearchResult) -> str` — two blocks `GUIDES` and `TICKETS`; one line per hit: `{rank:>2}. {score:.4f}  {heading_path or title}  [{via}]` then the first 200 characters of `content` (whitespace collapsed) indented on the next line; `(none)` for an empty block. `cli.search(text, --company, --module)` calls `kb_core.search.search(...)`; on `MaskingUnavailableError` prints `Search needs personal-data masking, which arrives in Phase 3.` to stderr and exits 2.
- [ ] **Step 1: Write the failing tests** — `format_results` on a hand-built `SearchResult` (rank, 4-decimal score, path, 200-char cut, `(none)`); CLI with `search` monkeypatched to raise `MaskingUnavailableError` → exit 2 and the message.
- [ ] **Step 2–4:** fail → implement → pass; suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(guides): readable search output; explain the masking gate`

---

### Task 10: Real-guide acceptance and measured facts

**Files:**
- Create: `tests/integration/test_real_guides.py` (marker `realguides`)
- Modify: `docs/design.md` §4.6 (measured counts for V 2.5.1)

**Interfaces:**
- Consumes: `build_guide_version` with FakeAI on the real PDFs (no OpenAI calls).
- [ ] **Step 1: Measure and record.** Run the pipeline (FakeAI, no DB writes needed beyond the test DB) on `Absence Management/HBS-HRM-ABS-UGD.pdf`; record in §4.6: number of numbered sections, heading-only sections, sections over 800 tokens, total chunks by type, body tokens, unique screenshots/icons/decorative. Replace the sentence "Section, token and heading-only counts for this version are re-measured in Phase 2 and recorded here." with the numbers.
- [ ] **Step 2: Write the tests** (skip if the guide is missing):
  - `test_absence_guide_counts_within_10_percent` (the recorded numbers ±10%).
  - `test_no_chunk_over_800_tokens`.
  - `test_no_header_footer_or_revision_text` (no chunk contains `HRM-HBS-ABS-UGD`, `Page ` + digits + ` of 148`, `Change Control`, or any name from the guide's Change Control "Author" column — read the names at test time from the PDF's last pages, never write them into the repo).
  - `test_appendix_a_is_error_messages_per_screen` (one `error_messages` chunk per distinct Page value; ≥ 1 known screen such as `Define Leave Types`).
  - `test_chapter_7_is_table_rows` (≥ 2 `table_rows` chunks whose path contains `Leave Entitlement Parameters`).
  - `test_cross_reference_links` (links include a target code from a `Refer to the Document` sentence).
  - `test_all_guides_parse` (every one of the 50 guides yields ≥ 1 chunk and no exception; `@pytest.mark.slow` too — may take minutes).
- [ ] **Step 3: Run** `uv run --offline pytest -q -m realguides tests/integration/test_real_guides.py` → pass (fix earlier tasks' code if a real-guide test exposes a defect; note each fix in the report).
- [ ] **Step 4: Full suites + lint gate pass.** **Step 5: Commit** — `test(guides): real-guide acceptance; record measured facts for the Absence guide`

---

### Task 11: Live one-time load on the machine's PostgreSQL (controller + owner)

Not a subagent task. Prerequisites the owner completes first: pgvector 0.8.7 installed; `OPENAI_API_KEY`, `VISION_MODEL` and `EMBEDDING_MODEL` set in `.env`; `DATABASE_URL` in `.env` set to `postgresql://kb:${POSTGRES_PASSWORD}@localhost:5432/kb`.

- [ ] **Step 1: Owner runs the setup** — `powershell -ExecutionPolicy Bypass -File scripts/setup_database.ps1` (types the `postgres` password when psql asks). Expected: three scripts succeed; "Next: uv run python -m guide_ingestor scan".
- [ ] **Step 2: Model check** — `uv run python -c "from kb_core.config import get_settings; from kb_core.ai import get_ai_client; get_ai_client(get_settings()).verify_models(probe_vision=True); print('models ok')"` → `models ok` (else fix the model names in `.env`).
- [ ] **Step 3: Cost estimate shown to the owner and approved** — from Task 10's measurements: total chunks × tokens for embeddings and unique screenshots + icons for vision calls across the 50 guides.
- [ ] **Step 4: Load** — `uv run python -m guide_ingestor scan` → `indexed=50 unchanged=0 inactivated=0 skipped=0 failed=0` (any `failed` is investigated and re-run; a re-run only processes failed/changed guides).
- [ ] **Step 5: Verify** — `psql` counts: 50 active guide documents, active chunks by type, `kb_images` rows, `modules` rows with folder names; a second `scan` reports `unchanged=50` with no AI calls.
