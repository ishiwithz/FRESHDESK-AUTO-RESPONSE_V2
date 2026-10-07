# Phase 0 — Skeleton Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A runnable project skeleton: tooling, typed settings for every spec §9 key, migration 0001, Typer CLI stubs, and a Docker Compose stack where `migrate` succeeds and `\d kb_chunks` shows the schema.

**Architecture:** Flat Python 3.12 packages (`kb_core`, `guide_ingestor`, `ticket_ingestor`, `admin_ui`) managed by uv and built into one Docker image. Compose runs `postgres` (pgvector), a one-shot `migrate` (Alembic), and the two ingestor `serve` processes (APScheduler with stub jobs). `admin_ui` gets CLI stubs only; its container and migration 0002 belong to Phase 2b.

**Tech Stack:** Python 3.12 · uv · pydantic-settings · psycopg 3 + pgvector · SQLAlchemy 2 + Alembic · Typer · APScheduler 3 · pytest · ruff · mypy (strict) · Docker Compose · `pgvector/pgvector:pg17`.

**Spec:** `docs/design.md` (§7 schema, §9 settings, §10 layout/Compose/CLI). Phase scope: `docs/build-phases.md` → Phase 0. Owner decisions: `docs/decisions.md`. Rules: `CLAUDE.md`.

## Global Constraints

- Python `>=3.12,<3.13` (`.python-version` = `3.12`); dependencies managed by uv; `uv.lock` committed.
- Postgres image `pgvector/pgvector:pg17`; host port bound to `127.0.0.1`; pgvector extension version ≥ `0.8.0`.
- Migration `0001` = the **first** ```sql block of spec §7, verbatim, plus `INSERT INTO modules (code, name) VALUES ('ABS', 'Absence');`. Revision id `"0001"`. Migration 0002 is **not** part of this phase.
- Settings: exactly one field per key in the spec §9 `.env` block (including the `ADMIN_*` / `ADMIN_UI_*` keys and `GUIDE_REQUEST_POLL_SECONDS`), field name = key in snake_case, default = the spec's value.
- Hard rules enforced by settings: `TICKET_STATUSES` may only be `5`; `TICKET_INCLUDE_PRIVATE_NOTES` must be `false` (CLAUDE.md rules 3, 4).
- No OpenAI or Freshdesk calls anywhere in this phase; no network calls in tests.
- No secrets in code. `.env` is git-ignored; `.env.example` is committed with `POSTGRES_PASSWORD` and API keys empty.
- One Docker image for every app container; Compose project name `peopleshr-kb`.
- Lint gate: `uv run ruff check . && uv run ruff format --check . && uv run mypy kb_core guide_ingestor ticket_ingestor admin_ui` — mypy `strict = true`.
- Tests: `uv run pytest -q` runs unit tests only (`testpaths = ["tests/unit"]`); `uv run pytest -q tests/integration` needs Postgres.
- Schedules use `TZ` (`Asia/Colombo`); the DB stores UTC.
- Logs: one JSON object per line on stdout; structured fields passed via `extra=` appear as top-level keys.
- **This host runs other projects' containers (including a Postgres on port 5432).** Only act on Compose project `peopleshr-kb`. Never run `docker compose down -v`, never stop, remove or prune anything outside this project.
- One commit per task; every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Host is Windows: run every command from the repo root (`C:\projects\FRESHDESK-AUTO-RESPONSE_V1`) in Git Bash or PowerShell, prefixing Python tools with `uv run`.

## Decisions this plan makes (spec is silent)

Task 2 records these in `docs/decisions.md` as rows 14–18:
14. `.env.example` sets `POSTGRES_PORT=5433` (host port) because 5432 is taken by another local project; Compose falls back to 5432 when unset.
15. `CLEANUP_DAY_OF_MONTH` accepts 1–28, so the clean-up runs in every month.
16. Migrations have no downgrade: `downgrade()` raises, because KB rows are never deleted (CLAUDE.md rule 6). Tests reset by recreating the `kb_test` database.
17. Each app service in Compose uses `entrypoint: ["python", "-m", "<package>"]` and `command: ["serve"]`, so `docker compose run --rm kb-guide-ingestor scan` works as CLAUDE.md shows; `migrate` uses `entrypoint: ["alembic"]`, `command: ["upgrade", "head"]`.
18. Unbuilt CLI commands print `<command>: not implemented yet (Phase N)` to stderr and exit 1; `backfill` prints `backfill is not enabled` and exits 1 (its permanent behaviour for now, spec §5.1).

## Review Focus

1. A `.env` saved on Windows with CRLF line endings → settings values must not keep a trailing `\r` (Task 2: `test_crlf_env_file`).
2. The integration fixture drops and recreates its database → it must refuse any database whose name does not end in `_test`, so a mis-set URL can never drop `kb` (Task 4: `test_require_test_db_name_refuses_real_db`).
3. `migrate` runs on every `docker compose up` → a second `alembic upgrade head` must be a no-op (Task 4: `test_upgrade_is_idempotent`; Task 5 step 9).
4. `docker compose stop` → `serve` must exit promptly with code 0, not hang until Docker's 10 s SIGKILL (Task 3: `test_shutdown_handler_stops_scheduler`; Task 5: `init: true` + timed stop in step 9).
5. Env values with stray spaces or other letter case (`TRUE`, `Same_Company`, ` PeoplesHR.com , hsenidbiz.com `, `info`) → accepted and normalised, not rejected (Task 2: `test_whitespace_and_case_are_normalised`).

---

### Task 1: Tooling and package skeleton

**Files:**
- Create: `pyproject.toml`, `.python-version`, `uv.lock` (generated), `.gitattributes`
- Create: `kb_core/__init__.py`, `guide_ingestor/__init__.py`, `ticket_ingestor/__init__.py`, `admin_ui/__init__.py` (empty except a one-line module docstring)
- Create: `tests/__init__.py`, `tests/unit/__init__.py`, `tests/unit/test_packages.py`
- Modify: `.gitignore` (add `dist/`, `.coverage`)

**Interfaces:**
- Consumes: nothing.
- Produces: an installable project (hatchling, wheel packages `kb_core`, `guide_ingestor`, `ticket_ingestor`, `admin_ui`) with every runtime dependency below locked; `uv run pytest`, `uv run ruff`, `uv run mypy` working.

- [ ] **Step 1: Install Python 3.12 for uv**

Run: `uv python install 3.12`
Expected: `Installed Python 3.12.x` (or "already installed").

- [ ] **Step 2: Write the failing test** `tests/unit/test_packages.py`

```python
import importlib
import sys

import pytest


def test_runs_on_python_312() -> None:
    assert sys.version_info[:2] == (3, 12)


@pytest.mark.parametrize("name", ["kb_core", "guide_ingestor", "ticket_ingestor", "admin_ui"])
def test_package_imports(name: str) -> None:
    importlib.import_module(name)
```

- [ ] **Step 3: Write `pyproject.toml`, `.python-version`, `.gitattributes`**

`pyproject.toml`:
- `[project]` name `peopleshr-kb`, version `0.1.0`, `requires-python = ">=3.12,<3.13"`.
- Runtime dependencies (lower bounds; let uv resolve the newest compatible): `psycopg[binary]>=3.2`, `pgvector>=0.3`, `numpy>=1.26`, `sqlalchemy>=2.0`, `alembic>=1.13`, `pydantic>=2.7`, `pydantic-settings>=2.7` (needs `NoDecode`), `python-dotenv>=1.0`, `httpx>=0.27`, `tenacity>=8.2`, `openai>=1.40`, `tiktoken>=0.7`, `pymupdf4llm>=0.0.17`, `presidio-analyzer>=2.2`, `spacy>=3.8,<3.9`, `en-core-web-lg @ https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl`, `apscheduler>=3.10,<4`, `typer>=0.12`, `fastapi>=0.115`, `jinja2>=3.1`, `uvicorn[standard]>=0.30`, `argon2-cffi>=23.1`, `python-multipart>=0.0.9`, `tzdata` (Windows has no IANA zone database).
- `[dependency-groups] dev`: `pytest>=8`, `ruff>=0.6`, `mypy>=1.11`, `pyyaml>=6`, `types-pyyaml`.
- `[build-system]` hatchling; `[tool.hatch.build.targets.wheel] packages = ["kb_core", "guide_ingestor", "ticket_ingestor", "admin_ui"]`; `[tool.hatch.metadata] allow-direct-references = true` (for the spaCy model URL).
- `[tool.ruff]` `line-length = 100`, `target-version = "py312"`; `[tool.ruff.lint] select = ["E", "F", "W", "I", "UP", "B", "SIM", "RUF", "N"]`.
- `[tool.mypy]` `python_version = "3.12"`, `strict = true`, `plugins = ["pydantic.mypy"]`; override `ignore_missing_imports = true` for `pgvector.*`, `apscheduler.*`, `pymupdf4llm.*`, `presidio_analyzer.*`, `spacy.*`.
- `[tool.pytest.ini_options]` `testpaths = ["tests/unit"]`, `addopts = "-ra --strict-markers"`, `pythonpath = ["."]`.

`.python-version`: `3.12`. `.gitattributes`: `* text=auto eol=lf`, `*.pdf binary`, `*.png binary`.

If the spaCy model release `3.8.0` does not match the resolved spaCy minor version, use the `en_core_web_lg` release whose version matches it (same URL pattern) and note it in the report.

- [ ] **Step 4: Run the test before the packages exist**

Run: `uv sync --no-install-project` (dependencies only — the project itself cannot build until its packages exist; the first sync downloads the ~560 MB spaCy model) then `uv run --no-sync pytest -q`
Expected: sync succeeds; tests FAIL — `ModuleNotFoundError: No module named 'kb_core'` (and the other three).

- [ ] **Step 5: Create the four package `__init__.py` files and `tests/__init__.py`, `tests/unit/__init__.py`**

- [ ] **Step 6: Run tests, lint and types**

Run: `uv sync` then `uv run pytest -q`
Expected: `5 passed`.
Run: `uv run python -c "import spacy; spacy.load('en_core_web_lg'); print('model ok')"`
Expected: `model ok`, no version-compatibility warning.
Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy kb_core guide_ingestor ticket_ingestor admin_ui`
Expected: `All checks passed!`, `N files already formatted`, `Success: no issues found`.

- [ ] **Step 7: Renormalise line endings and commit**

```bash
git add --renormalize .
git add pyproject.toml .python-version uv.lock .gitattributes .gitignore kb_core guide_ingestor ticket_ingestor admin_ui tests
git commit -m "build: add uv project, tooling config and package skeleton"
```

---

### Task 2: Settings (`kb_core/config.py`) and `.env.example`

**Files:**
- Create: `kb_core/config.py`, `.env.example`, `tests/unit/test_config.py`
- Modify: `docs/decisions.md` (append rows 14–18 from "Decisions this plan makes", dated 2026-10-07)

**Interfaces:**
- Consumes: Task 1 project.
- Produces:
  - `class Settings(pydantic_settings.BaseSettings)` with the fields in the table below. `model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True, case_sensitive=False)`.
  - `class MissingSettingError(RuntimeError)`.
  - `Settings.require(self, field: str) -> str` — returns the field's value as a plain `str` (unwrapping `SecretStr`); raises `MissingSettingError("<ENV_KEY> is not set")` when it is `None`.
  - `get_settings() -> Settings` — cached with `functools.lru_cache(maxsize=1)`.

| Env key | Field | Type / rule | Default |
| --- | --- | --- | --- |
| POSTGRES_PASSWORD | postgres_password | `SecretStr \| None` | `None` |
| DATABASE_URL | database_url | `str`, required | — |
| OPENAI_API_KEY | openai_api_key | `SecretStr \| None` | `None` |
| OPENAI_BASE_URL | openai_base_url | `str \| None` | `None` |
| EMBEDDING_MODEL | embedding_model | `str` | `"text-embedding-3-large"` |
| EMBEDDING_DIMENSIONS | embedding_dimensions | `int`, ≥ 1 | `1024` |
| LLM_MODEL | llm_model | `str` | `"gpt-6-luna"` |
| VISION_MODEL | vision_model | `str` | `"gpt-6-luna"` |
| USE_BATCH_API | use_batch_api | `bool` | `True` |
| FRESHDESK_DOMAIN | freshdesk_domain | `str \| None` | `None` |
| FRESHDESK_API_KEY | freshdesk_api_key | `SecretStr \| None` | `None` |
| FRESHDESK_CALLS_PER_MINUTE | freshdesk_calls_per_minute | `int`, ≥ 1 | `30` |
| TICKET_STATUSES | ticket_statuses | `Annotated[list[int], NoDecode]`, comma-split, must equal `[5]` | `[5]` |
| TICKET_INCLUDE_PRIVATE_NOTES | ticket_include_private_notes | `bool`, must be `False` | `False` |
| TICKET_KB_SCOPE | ticket_kb_scope | `Literal["same_company", "same_company_first", "all"]`, stripped + lower-cased first | `"same_company"` |
| TICKET_MAX_AGE_YEARS | ticket_max_age_years | `int`, ≥ 1 | `5` |
| GUIDES_DIR | guides_dir | `Path` | `Path("/kb/user-guides")` |
| IMAGES_DIR | images_dir | `Path` | `Path("/kb/images")` |
| GUIDE_FILE_PATTERN | guide_file_pattern | `str`; must compile and contain named group `module` | `r"HBS-HRM-(?P<module>[A-Z]+)-UGD"` |
| MAX_CHUNK_TOKENS | max_chunk_tokens | `int`, ≥ 1 | `800` |
| TZ | tz | `str`; must load with `zoneinfo.ZoneInfo` | `"Asia/Colombo"` |
| DAILY_SYNC_TIME | daily_sync_time | `datetime.time` | `time(2, 0)` |
| GUIDE_SCAN_TIME | guide_scan_time | `datetime.time` | `time(1, 30)` |
| CLEANUP_DAY_OF_MONTH | cleanup_day_of_month | `int`, 1–28 | `1` |
| LOG_LEVEL | log_level | `Literal["DEBUG", "INFO", "WARNING", "ERROR"]`, stripped + upper-cased first | `"INFO"` |
| GUIDE_REQUEST_POLL_SECONDS | guide_request_poll_seconds | `int`, ≥ 5 | `30` |
| ADMIN_UI_BIND | admin_ui_bind | `str` | `"127.0.0.1"` |
| ADMIN_UI_PORT | admin_ui_port | `int`, 1–65535 | `8080` |
| ADMIN_DEFAULT_PASSWORD | admin_default_password | `SecretStr \| None` | `None` |
| ADMIN_UI_ALLOWED_DOMAINS | admin_ui_allowed_domains | `Annotated[list[str], NoDecode]`; comma-split, stripped, lower-cased, empties dropped | `["peopleshr.com", "hsenidbiz.com"]` |
| ADMIN_UI_MAX_UPLOAD_MB | admin_ui_max_upload_mb | `int`, ≥ 1 | `100` |
| ADMIN_UI_SECURE_COOKIES | admin_ui_secure_cookies | `bool` | `True` |
| ADMIN_UI_SESSION_IDLE_MINUTES | admin_ui_session_idle_minutes | `int`, ≥ 1 | `60` |
| ADMIN_UI_SESSION_MAX_HOURS | admin_ui_session_max_hours | `int`, ≥ 1 | `12` |
| ADMIN_UI_LOCKOUT_ATTEMPTS | admin_ui_lockout_attempts | `int`, ≥ 1 | `5` |
| ADMIN_UI_LOCKOUT_MINUTES | admin_ui_lockout_minutes | `int`, ≥ 1 | `15` |
| ADMIN_UI_TRUSTED_PROXIES | admin_ui_trusted_proxies | `Annotated[list[str], NoDecode]`; comma-split, stripped, empties dropped | `[]` |

Validation error messages: `TICKET_STATUSES` → must mention `Closed (5)`; `TICKET_INCLUDE_PRIVATE_NOTES` → must mention `private notes`.

`.env.example`: the spec §9 `.env` block copied verbatim (same keys, order, values and comments), then:
```
# Host port for Postgres (127.0.0.1 only). 5433 avoids a clash with another local PostgreSQL.
POSTGRES_PORT=5433
```
and a comment above `POSTGRES_PASSWORD=`: `# letters and digits only — it is placed inside DATABASE_URL`. `POSTGRES_PORT` is used by Compose and tests only; it is **not** a `Settings` field.

- [ ] **Step 1: Write the failing tests** `tests/unit/test_config.py`

A fixture `clean_env(monkeypatch, tmp_path)` deletes every environment variable whose name is a `Settings` field upper-cased (plus `POSTGRES_PORT`) and `chdir`s to `tmp_path`, so neither the OS environment nor a developer `.env` leaks in. Every test uses it. `REPO = Path(__file__).resolve().parents[2]`. Helper `env_keys(path: Path) -> list[str]` returns every `^([A-Z][A-Z0-9_]*)=` key in a file, in order; `spec_env_keys()` applies the same pattern to the first fenced block after the `## 9.` heading of `REPO / "docs/design.md"`. `test_env_example_loads` relies on python-dotenv interpolating `${POSTGRES_PASSWORD}` (empty in the example) inside `DATABASE_URL`.

```python
URL = "postgresql://kb:pw@localhost:5433/kb"

def test_defaults_match_spec(clean_env) -> None:
    s = Settings(_env_file=None, database_url=URL)
    assert s.embedding_model == "text-embedding-3-large"
    assert s.embedding_dimensions == 1024
    assert (s.llm_model, s.vision_model) == ("gpt-6-luna", "gpt-6-luna")
    assert s.use_batch_api is True
    assert s.freshdesk_calls_per_minute == 30
    assert s.ticket_statuses == [5]
    assert s.ticket_include_private_notes is False
    assert s.ticket_kb_scope == "same_company"
    assert s.ticket_max_age_years == 5
    assert s.guides_dir == Path("/kb/user-guides") and s.images_dir == Path("/kb/images")
    assert s.guide_file_pattern == r"HBS-HRM-(?P<module>[A-Z]+)-UGD"
    assert s.max_chunk_tokens == 800
    assert s.tz == "Asia/Colombo"
    assert (s.daily_sync_time, s.guide_scan_time) == (time(2, 0), time(1, 30))
    assert s.cleanup_day_of_month == 1 and s.log_level == "INFO"
    assert s.guide_request_poll_seconds == 30
    assert (s.admin_ui_bind, s.admin_ui_port) == ("127.0.0.1", 8080)
    assert s.admin_ui_allowed_domains == ["peopleshr.com", "hsenidbiz.com"]
    assert s.admin_ui_max_upload_mb == 100 and s.admin_ui_secure_cookies is True
    assert (s.admin_ui_session_idle_minutes, s.admin_ui_session_max_hours) == (60, 12)
    assert (s.admin_ui_lockout_attempts, s.admin_ui_lockout_minutes) == (5, 15)
    assert s.admin_ui_trusted_proxies == []
    assert s.openai_api_key is None and s.openai_base_url is None and s.admin_default_password is None

def test_settings_fields_are_exactly_the_spec_keys(clean_env) -> None:
    assert {f.upper() for f in Settings.model_fields} == set(spec_env_keys())

def test_env_example_lists_spec_keys_in_order(clean_env) -> None:
    example_keys = [k for k in env_keys(REPO / ".env.example") if k != "POSTGRES_PORT"]
    assert example_keys == spec_env_keys()

def test_env_example_loads(clean_env) -> None:
    s = Settings(_env_file=REPO / ".env.example")
    assert s.database_url == "postgresql://kb:@postgres:5432/kb"
    assert s.openai_base_url is None and s.admin_ui_trusted_proxies == []
    assert s.admin_default_password is not None
    assert s.admin_default_password.get_secret_value() == "admin123"

def test_crlf_env_file(clean_env, tmp_path) -> None:          # Review Focus 1
    env = tmp_path / "crlf.env"
    env.write_bytes(b"DATABASE_URL=postgresql://x\r\nTICKET_KB_SCOPE=all\r\nLOG_LEVEL=DEBUG\r\n")
    s = Settings(_env_file=env)
    assert (s.database_url, s.ticket_kb_scope, s.log_level) == ("postgresql://x", "all", "DEBUG")

def test_whitespace_and_case_are_normalised(clean_env, monkeypatch) -> None:   # Review Focus 5
    monkeypatch.setenv("ADMIN_UI_ALLOWED_DOMAINS", " PeoplesHR.com , hsenidbiz.com ,")
    monkeypatch.setenv("USE_BATCH_API", "TRUE")
    monkeypatch.setenv("TICKET_KB_SCOPE", " Same_Company ")
    monkeypatch.setenv("LOG_LEVEL", "info")
    monkeypatch.setenv("TICKET_STATUSES", " 5 ")
    s = Settings(_env_file=None, database_url=URL)
    assert s.admin_ui_allowed_domains == ["peopleshr.com", "hsenidbiz.com"]
    assert s.use_batch_api is True and s.ticket_kb_scope == "same_company"
    assert s.log_level == "INFO" and s.ticket_statuses == [5]
```

Parametrised rejection tests — each sets one env var, builds `Settings(_env_file=None, database_url=URL)`, and expects `pydantic.ValidationError` whose text contains the given fragment:

| Test id | Env | Value | Fragment |
| --- | --- | --- | --- |
| resolved | TICKET_STATUSES | `4` | `Closed (5)` |
| mixed | TICKET_STATUSES | `5,4` | `Closed (5)` |
| private | TICKET_INCLUDE_PRIVATE_NOTES | `true` | `private notes` |
| scope | TICKET_KB_SCOPE | `everyone` | `ticket_kb_scope` |
| no-group | GUIDE_FILE_PATTERN | `HBS-HRM-[A-Z]+-UGD` | `module` |
| bad-regex | GUIDE_FILE_PATTERN | `(` | `guide_file_pattern` |
| tz | TZ | `Mars/Base` | `tz` |
| time | DAILY_SYNC_TIME | `25:00` | `daily_sync_time` |
| day | CLEANUP_DAY_OF_MONTH | `29` | `cleanup_day_of_month` |
| poll | GUIDE_REQUEST_POLL_SECONDS | `1` | `guide_request_poll_seconds` |

Plus:
- `test_database_url_required`: `Settings(_env_file=None)` raises `ValidationError` containing `database_url`.
- `test_empty_values_are_unset`: `OPENAI_API_KEY=""`, `OPENAI_BASE_URL=""` → both `None`.
- `test_require_missing_names_env_key`: `Settings(...).require("openai_api_key")` raises `MissingSettingError` with message `OPENAI_API_KEY is not set`.
- `test_require_returns_plain_secret`: with `OPENAI_API_KEY=sk-test`, `require("openai_api_key") == "sk-test"`; `require("database_url") == URL`.

- [ ] **Step 2: Run the tests to see them fail**

Run: `uv run pytest -q tests/unit/test_config.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'kb_core.config'` (collection error).

- [ ] **Step 3: Implement `kb_core/config.py` and write `.env.example`** per the table and rules above.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest -q tests/unit/test_config.py`
Expected: all pass (≈ 21 tests).

- [ ] **Step 5: Append decisions 14–18 to `docs/decisions.md`; run the lint gate and full unit suite**

Run: `uv run pytest -q` → all pass. Lint gate (Global Constraints) → clean.

- [ ] **Step 6: Commit**

```bash
git add kb_core/config.py .env.example tests/unit/test_config.py docs/decisions.md
git commit -m "feat(config): typed settings for every spec §9 key and .env.example"
```

---

### Task 3: Logging, service runner, Typer CLIs and schedulers

**Files:**
- Create: `kb_core/logs.py`, `kb_core/service.py`
- Create: `guide_ingestor/__main__.py`, `guide_ingestor/cli.py`
- Create: `ticket_ingestor/__main__.py`, `ticket_ingestor/cli.py`
- Create: `admin_ui/__main__.py`, `admin_ui/cli.py`
- Test: `tests/unit/test_logs.py`, `tests/unit/test_service.py`, `tests/unit/test_cli.py`, `tests/unit/test_schedule.py`

**Interfaces:**
- Consumes: `kb_core.config.Settings`, `get_settings()` (Task 2).
- Produces:
  - `kb_core.logs.configure_logging(level: str) -> None` — root logger → one `StreamHandler(sys.stdout)` with `JsonFormatter`; each record becomes one JSON line with keys `ts` (UTC ISO-8601), `level`, `logger`, `msg`, plus every `extra=` field; replaces existing handlers (idempotent).
  - `kb_core.service.make_shutdown_handler(scheduler: BaseScheduler) -> Callable[[int, FrameType | None], None]` — the handler calls `scheduler.shutdown(wait=False)` and logs `shutdown requested` with `signal` field.
  - `kb_core.service.run_forever(scheduler: BlockingScheduler, service: str) -> None` — installs the handler for `SIGTERM` and `SIGINT`, logs `scheduler started` with fields `service` and `jobs` (list of `{"id", "next_run"}`, ISO-8601 with offset; jobs have no `next_run_time` before `start()`, so compute it with `job.trigger.get_next_fire_time(None, now)`), then `scheduler.start()` (blocks).
  - `kb_core.service.not_implemented(command: str, phase: str) -> NoReturn` — `typer.echo(f"{command}: not implemented yet ({phase})", err=True)` then `raise typer.Exit(1)`.
  - `guide_ingestor.cli.app: typer.Typer` — commands `serve`, `scan`, `search TEXT [--company INT] [--module TEXT]`.
  - `guide_ingestor.cli.build_scheduler(settings: Settings) -> BlockingScheduler` — `timezone=ZoneInfo(settings.tz)`; one job id `guide_scan`, `CronTrigger(hour=settings.guide_scan_time.hour, minute=settings.guide_scan_time.minute, timezone=…)`, func `scheduled_scan` (logs a warning `guide scan not implemented yet`, returns `None`).
  - `ticket_ingestor.cli.app: typer.Typer` — commands `serve`, `sync [--date YYYY-MM-DD]`, `ticket ID [--dry-run]`, `cleanup`, `backfill [--from YYYY-MM]`.
  - `ticket_ingestor.cli.build_scheduler(settings: Settings) -> BlockingScheduler` — job `daily_sync` at `daily_sync_time`; job `monthly_cleanup` at `CronTrigger(day=settings.cleanup_day_of_month, hour=3, minute=0)` (spec §5.1: 03:00); both in `settings.tz`; stub funcs log a warning and return `None`.
  - `admin_ui.cli.app: typer.Typer` — commands `serve`, `reset-admin-password`.
  - Each `__main__.py`: `from <pkg>.cli import app; app()` (guarded by `if __name__ == "__main__":`), so `python -m <pkg>` works.
  - `serve` (both ingestors): `s = get_settings()`, `configure_logging(s.log_level)`, `run_forever(build_scheduler(s), "<pkg>")`.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_logs.py`:
```python
def test_json_line_with_extra_fields(capsys) -> None:
    configure_logging("INFO")
    logging.getLogger("t").info("hello", extra={"run_id": 7, "file": "a.pdf"})
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["msg"] == "hello" and line["level"] == "INFO" and line["logger"] == "t"
    assert line["run_id"] == 7 and line["file"] == "a.pdf" and "ts" in line

def test_level_filters_debug(capsys) -> None:
    configure_logging("WARNING")
    logging.getLogger("t").info("quiet")
    assert capsys.readouterr().out == ""
```

`tests/unit/test_service.py` (Review Focus 4):
```python
def test_shutdown_handler_stops_scheduler() -> None:
    fake = Mock()
    make_shutdown_handler(fake)(signal.SIGTERM, None)
    fake.shutdown.assert_called_once_with(wait=False)

def test_not_implemented_exits_1(capsys) -> None:
    with pytest.raises(typer.Exit) as exc:
        not_implemented("scan", "Phase 2")
    assert exc.value.exit_code == 1
    assert "scan: not implemented yet (Phase 2)" in capsys.readouterr().err
```

`tests/unit/test_cli.py` (use `typer.testing.CliRunner`; check `result.output`, which includes stderr):
- `test_help_lists_commands`, parametrised: guide → `serve`, `scan`, `search`; ticket → `serve`, `sync`, `ticket`, `cleanup`, `backfill`; admin → `serve`, `reset-admin-password`.
- `test_stub_commands_exit_1`, parametrised `(app, args, phase)`:
  `(guide, ["scan"], "Phase 2")`, `(guide, ["search", "leave balance not showing", "--company", "42", "--module", "ABS"], "Phase 2")`, `(ticket, ["sync"], "Phase 4")`, `(ticket, ["sync", "--date", "2026-10-06"], "Phase 4")`, `(ticket, ["ticket", "12345", "--dry-run"], "Phase 4")`, `(ticket, ["cleanup"], "Phase 4")`, `(admin, ["serve"], "Phase 2b")`, `(admin, ["reset-admin-password"], "Phase 2b")` → `exit_code == 1` and `f"not implemented yet ({phase})"` in output.
- `test_backfill_not_enabled`: `["backfill"]` and `["backfill", "--from", "2026-01"]` → exit 1, `backfill is not enabled` in output.
- `test_usage_errors_exit_2`, parametrised: ticket `["sync", "--date", "2026-13-01"]`, ticket `["backfill", "--from", "2026-1"]`, ticket `["ticket", "abc"]`, guide `["search"]` → `exit_code == 2`.

`tests/unit/test_schedule.py` — settings built as `Settings(_env_file=None, database_url="postgresql://x")` (use the same env-clearing fixture approach as Task 2); `COLOMBO = ZoneInfo("Asia/Colombo")`; `NOW = datetime(2026, 10, 7, 12, 0, tzinfo=COLOMBO)`; `next_fire(job) = job.trigger.get_next_fire_time(None, NOW)`:
- `test_guide_scan_at_0130_colombo`: only job id `guide_scan`; `next_fire == datetime(2026, 10, 8, 1, 30, tzinfo=COLOMBO)`.
- `test_guide_scan_time_configurable`: `GUIDE_SCAN_TIME=23:15` → `datetime(2026, 10, 7, 23, 15, tzinfo=COLOMBO)`.
- `test_ticket_jobs`: job ids `{"daily_sync", "monthly_cleanup"}`; `daily_sync` → `datetime(2026, 10, 8, 2, 0, tzinfo=COLOMBO)`; `monthly_cleanup` → `datetime(2026, 11, 1, 3, 0, tzinfo=COLOMBO)`.
- `test_stub_jobs_log_and_return` (caplog): calling each job's `func()` returns `None` and logs a WARNING containing `not implemented yet`.

- [ ] **Step 2: Run to see them fail**

Run: `uv run pytest -q tests/unit/test_logs.py tests/unit/test_service.py tests/unit/test_cli.py tests/unit/test_schedule.py`
Expected: FAIL — collection errors (`No module named 'kb_core.logs'`, `'guide_ingestor.cli'`, …).

- [ ] **Step 3: Implement the modules** per the Interfaces block. `--date` uses Typer's `datetime` type with `formats=["%Y-%m-%d"]`; `--from` is `typer.Option(None, "--from")` on a parameter named `from_month`, validated by a callback against `^\d{4}-(0[1-9]|1[0-2])$` (raise `typer.BadParameter`). `ticket ID` is an `int` argument. None of the stub commands load settings.

- [ ] **Step 4: Run the tests**

Run: same command as Step 2.
Expected: all pass.
Run: `uv run python -m ticket_ingestor backfill` → prints `backfill is not enabled`, exit code 1 (`echo $?` / `$LASTEXITCODE`).

- [ ] **Step 5: Full unit suite + lint gate** → all pass / clean.

- [ ] **Step 6: Commit**

```bash
git add kb_core/logs.py kb_core/service.py guide_ingestor ticket_ingestor admin_ui tests/unit
git commit -m "feat(cli): Typer CLI stubs, JSON logging and scheduled serve loops"
```

---

### Task 4: Database — Alembic, migration 0001, `kb_core/db.py`, Postgres service

**Files:**
- Create: `alembic.ini`, `migrations/env.py`, `migrations/script.py.mako`, `migrations/versions/0001_initial_schema.py`
- Create: `kb_core/db.py`
- Create: `docker-compose.yml` (top-level `name: peopleshr-kb` and the `postgres` service only; Task 5 adds the rest)
- Create: `tests/support/__init__.py`, `tests/support/testdb.py`
- Test: `tests/unit/test_migration_sql.py`, `tests/unit/test_db_urls.py`, `tests/integration/__init__.py`, `tests/integration/conftest.py`, `tests/integration/test_schema.py`
- Local only (never committed): `.env` copied from `.env.example` with `POSTGRES_PASSWORD` set to a random 24-character letters-and-digits value.

**Interfaces:**
- Consumes: `get_settings()` (Task 2).
- Produces:
  - `kb_core.db.connect(dsn: str | None = None) -> psycopg.Connection[dict[str, Any]]` — `dsn` defaults to `get_settings().database_url`; `row_factory=dict_row`; calls `pgvector.psycopg.register_vector(conn)`.
  - `kb_core.db.sqlalchemy_url(dsn: str) -> str` — `postgresql://` or `postgres://` → `postgresql+psycopg://`; an existing `postgresql+psycopg://` is returned unchanged; anything else raises `ValueError`.
  - `migrations/versions/0001_initial_schema.py`: `revision = "0001"`, `down_revision = None`, module constants `SCHEMA_SQL` (spec §7 first ```sql block, verbatim) and `SEED_SQL = "INSERT INTO modules (code, name) VALUES ('ABS', 'Absence');"`; `upgrade()` runs both through `op.get_bind().exec_driver_sql(...)` (no bind-parameter parsing); `downgrade()` raises `RuntimeError("Downgrades are not supported: KB rows are never deleted (CLAUDE.md rule 6).")`.
  - `migrations/env.py`: URL = `config.get_main_option("sqlalchemy.url")` if set, else `sqlalchemy_url(get_settings().database_url)`; online and offline modes; `target_metadata = None`.
  - `alembic.ini`: `script_location = migrations`, `prepend_sys_path = .`, `sqlalchemy.url` left empty.
  - `tests.support.testdb.build_test_dsn(env: Mapping[str, str]) -> str` — `env["TEST_DATABASE_URL"]` if present, else `postgresql://kb:{POSTGRES_PASSWORD}@127.0.0.1:{POSTGRES_PORT or 5432}/kb_test`.
  - `tests.support.testdb.require_test_db_name(dsn: str) -> str` — returns the database name; raises `ValueError` unless it ends with `_test`.
  - `docker-compose.yml` `postgres` service: image `pgvector/pgvector:pg17`; env `POSTGRES_USER=kb`, `POSTGRES_DB=kb`, `POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}`; ports `"127.0.0.1:${POSTGRES_PORT:-5432}:5432"`; named volume `pgdata`; healthcheck `pg_isready -U kb -d kb` every 5 s, 20 retries.

- [ ] **Step 1: Write the failing unit tests**

`tests/unit/test_migration_sql.py` — load the migration module with `importlib.util.spec_from_file_location` (the versions folder is not a package); `norm(s) = " ".join(s.split())`; `spec_schema_sql()` = the first ```sql block after `## 7.` in `docs/design.md`:
```python
def test_migration_0001_is_the_spec_sql_verbatim() -> None:
    assert norm(mod.SCHEMA_SQL) == norm(spec_schema_sql())

def test_seed_is_absence() -> None:
    assert norm(mod.SEED_SQL) == "INSERT INTO modules (code, name) VALUES ('ABS', 'Absence');"

def test_revision_ids() -> None:
    assert (mod.revision, mod.down_revision) == ("0001", None)

def test_downgrade_is_refused() -> None:
    with pytest.raises(RuntimeError, match="never deleted"):
        mod.downgrade()
```

`tests/unit/test_db_urls.py`:
```python
@pytest.mark.parametrize("raw", ["postgresql://kb:pw@h:5433/kb", "postgres://kb:pw@h:5433/kb",
                                 "postgresql+psycopg://kb:pw@h:5433/kb"])
def test_sqlalchemy_url(raw: str) -> None:
    assert sqlalchemy_url(raw) == "postgresql+psycopg://kb:pw@h:5433/kb"

def test_sqlalchemy_url_rejects_other_schemes() -> None:
    with pytest.raises(ValueError):
        sqlalchemy_url("mysql://kb:pw@h/kb")

def test_test_dsn_from_parts() -> None:
    assert build_test_dsn({"POSTGRES_PASSWORD": "pw", "POSTGRES_PORT": "5433"}) == \
        "postgresql://kb:pw@127.0.0.1:5433/kb_test"
    assert build_test_dsn({"POSTGRES_PASSWORD": "pw"}).endswith("@127.0.0.1:5432/kb_test")
    assert build_test_dsn({"TEST_DATABASE_URL": "postgresql://a:b@c:1/x_test"}) == "postgresql://a:b@c:1/x_test"

def test_require_test_db_name_refuses_real_db() -> None:          # Review Focus 2
    assert require_test_db_name("postgresql://kb:pw@127.0.0.1:5433/kb_test") == "kb_test"
    for bad in ["postgresql://kb:pw@127.0.0.1:5433/kb", "postgresql://kb:pw@h:1/kb_testing",
                "postgresql://kb:pw@h:1/postgres"]:
        with pytest.raises(ValueError):
            require_test_db_name(bad)
```

- [ ] **Step 2: Run to see them fail**

Run: `uv run pytest -q tests/unit/test_migration_sql.py tests/unit/test_db_urls.py`
Expected: FAIL — migration file / `kb_core.db` / `tests.support.testdb` not found.

- [ ] **Step 3: Implement** `kb_core/db.py`, `tests/support/testdb.py`, Alembic files and migration 0001 per the Interfaces block (copy the SQL from the spec; do not retype it).

- [ ] **Step 4: Run the unit tests**

Run: same as Step 2. Expected: all pass.

- [ ] **Step 5: Write the integration tests**

`tests/integration/conftest.py`:
- Session fixture `migrated_dsn() -> str`: `env = {**dotenv_values(REPO / ".env"), **os.environ}`; `dsn = build_test_dsn(env)`; `name = require_test_db_name(dsn)`; connect with `autocommit=True` to the same server's `postgres` database; `DROP DATABASE IF EXISTS {name} WITH (FORCE)`; `CREATE DATABASE {name}` (use `psycopg.sql.Identifier`); run `alembic.command.upgrade(cfg, "head")` with `cfg = Config(REPO / "alembic.ini")`, `cfg.set_main_option("script_location", str(REPO / "migrations"))`, `cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(dsn))`. On `psycopg.OperationalError` call `pytest.fail("Postgres not reachable at 127.0.0.1:<port> — run: docker compose up -d postgres")` (never skip).
- Function fixture `db(migrated_dsn)`: `conn = connect(migrated_dsn)`; yield; `conn.rollback()`; `conn.close()`.

`tests/integration/test_schema.py`:
- `test_all_tables_exist`: tables in schema `public` == `{"modules", "kb_documents", "kb_chunks", "kb_images", "kb_chunk_images", "kb_document_links", "sync_state", "ingestion_runs", "ingestion_items", "alembic_version"}`.
- `test_kb_chunks_columns`: `{attname: format_type(atttypid, atttypmod)}` for `kb_chunks` (attnum > 0, not dropped) == `{"id": "uuid", "document_id": "uuid", "chunk_index": "integer", "chunk_type": "text", "heading_path": "text", "section_number": "text", "page_from": "integer", "page_to": "integer", "embed_text": "text", "content": "text", "module_code": "text", "company_id": "bigint", "closed_at": "date", "is_active": "boolean", "embedding": "vector(1024)", "embedding_model": "text", "tsv": "tsvector", "metadata": "jsonb"}`; and `tsv` has `attgenerated = 's'`.
- `test_indexes`: from `pg_indexes`: `kb_chunks_embedding` def contains `USING hnsw` and `vector_cosine_ops`; `kb_chunks_tsv` contains `USING gin`; `kb_chunks_filter` contains `WHERE is_active`; `kb_documents_one_active` contains `UNIQUE` and `WHERE (status = 'active'::text)`.
- `test_extensions`: `vector` installed with version ≥ `0.8.0` (compare as integer tuples); `pgcrypto` installed.
- `test_modules_seeded`: `SELECT code, name FROM modules` == `[{"code": "ABS", "name": "Absence"}]`.
- `test_one_active_document_per_source`: insert `('ticket', '123', 1, 'T', 'h1')` active → ok; a second active row for `('ticket', '123', 2, …)` raises `psycopg.errors.UniqueViolation`; after `ROLLBACK`, inserting v1 `inactive` + v2 `active` succeeds.
- `test_status_check`: `status = 'bogus'` raises `psycopg.errors.CheckViolation`.
- `test_embedding_round_trip`: insert a guide document and one chunk with `numpy.arange(1024, dtype=numpy.float32) / 1024`, `content = 'Leave balance is shown on the dashboard'`; read back — embedding equals the input (`numpy.allclose`), and `tsv @@ to_tsquery('english', 'balance')` is true.
- `test_upgrade_is_idempotent` (Review Focus 3): run `alembic.command.upgrade(cfg, "head")` again → no error; `SELECT version_num FROM alembic_version` == `"0001"`.

- [ ] **Step 6: Start Postgres and run the integration tests**

Create the local `.env` (from `.env.example`, `POSTGRES_PASSWORD` = random 24 letters/digits, `POSTGRES_PORT=5433`). Do not commit it.
Run: `docker compose up -d postgres` then `docker compose ps postgres`
Expected: `peopleshr-kb-postgres-1 … Up … (healthy)  127.0.0.1:5433->5432/tcp`.
Run: `uv run pytest -q tests/integration`
Expected: `9 passed`.

- [ ] **Step 7: Full unit suite + lint gate** → all pass / clean. Confirm `git status` does not list `.env`.

- [ ] **Step 8: Commit**

```bash
git add alembic.ini migrations kb_core/db.py docker-compose.yml tests/support tests/unit tests/integration
git commit -m "feat(db): migration 0001 from spec §7, db helpers and Postgres service"
```

---

### Task 5: Docker image, Compose app services, end-to-end check

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `tests/unit/test_compose.py`
- Modify: `docker-compose.yml` (add `migrate`, `kb-guide-ingestor`, `kb-ticket-ingestor`)

**Interfaces:**
- Consumes: CLIs (Task 3), Alembic (Task 4), `.env` (Task 4).
- Produces (Phase 2b adds `kb-admin` to this file):
  - YAML anchor `x-app: &app` with `build: .`, `image: peopleshr-kb:latest`, `env_file: .env`, `init: true`, and `environment: DATABASE_URL: postgresql://kb:${POSTGRES_PASSWORD}@postgres:5432/kb`.
  - `migrate`: `<<: *app`, `entrypoint: ["alembic"]`, `command: ["upgrade", "head"]`, `restart: "no"`, depends on `postgres: condition: service_healthy`.
  - `kb-guide-ingestor`: `<<: *app`, `entrypoint: ["python", "-m", "guide_ingestor"]`, `command: ["serve"]`, volumes `./data/user-guides:/kb/user-guides:ro` and `./data/images:/kb/images`, depends on `migrate: condition: service_completed_successfully`, `restart: unless-stopped`.
  - `kb-ticket-ingestor`: same pattern with `ticket_ingestor`, no volumes.
  - `Dockerfile`: `FROM python:3.12-slim`; uv copied from `ghcr.io/astral-sh/uv:0.10.12`; `UV_PROJECT_ENVIRONMENT=/opt/venv`, `PATH=/opt/venv/bin:$PATH`, `UV_COMPILE_BYTECODE=1`, `UV_LINK_MODE=copy`, `PYTHONUNBUFFERED=1`; `WORKDIR /app`; dependency layer `uv sync --locked --no-dev --no-install-project` (copy only `pyproject.toml`, `uv.lock`, `.python-version` first); then copy the source and `uv sync --locked --no-dev`; `RUN python -c "import spacy; spacy.load('en_core_web_lg')"` (build fails if the model is missing); non-root user `kb` (uid 10001) owning `/kb/images`; `mkdir -p /kb/user-guides /kb/images`.
  - `.dockerignore`: `.git`, `.venv`, `.env`, `data/`, `tests/`, `docs/`, `.superpowers/`, `.claude/`, `**/__pycache__`, `.mypy_cache`, `.ruff_cache`, `.pytest_cache`.

- [ ] **Step 1: Write the failing test** `tests/unit/test_compose.py` (loads `docker-compose.yml` with `yaml.safe_load`; anchors resolve on load):

```python
def test_project_name() -> None:
    assert compose["name"] == "peopleshr-kb"

def test_postgres_bound_to_localhost() -> None:
    pg = compose["services"]["postgres"]
    assert pg["image"] == "pgvector/pgvector:pg17"
    assert all(str(p).startswith("127.0.0.1:") for p in pg["ports"])

def test_app_services_share_one_image() -> None:
    names = ["migrate", "kb-guide-ingestor", "kb-ticket-ingestor"]
    assert {compose["services"][n]["image"] for n in names} == {"peopleshr-kb:latest"}

def test_entrypoints_allow_run_subcommands() -> None:
    s = compose["services"]
    assert (s["migrate"]["entrypoint"], s["migrate"]["command"]) == (["alembic"], ["upgrade", "head"])
    assert s["kb-guide-ingestor"]["entrypoint"] == ["python", "-m", "guide_ingestor"]
    assert s["kb-ticket-ingestor"]["entrypoint"] == ["python", "-m", "ticket_ingestor"]
    assert s["kb-guide-ingestor"]["command"] == s["kb-ticket-ingestor"]["command"] == ["serve"]

def test_guides_mounted_read_only() -> None:
    vols = compose["services"]["kb-guide-ingestor"]["volumes"]
    assert "./data/user-guides:/kb/user-guides:ro" in vols
    assert "./data/images:/kb/images" in vols

def test_ingestors_wait_for_migrate() -> None:
    for n in ["kb-guide-ingestor", "kb-ticket-ingestor"]:
        dep = compose["services"][n]["depends_on"]["migrate"]
        assert dep["condition"] == "service_completed_successfully"

def test_app_services_use_init() -> None:              # Review Focus 4
    for n in ["migrate", "kb-guide-ingestor", "kb-ticket-ingestor"]:
        assert compose["services"][n]["init"] is True
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest -q tests/unit/test_compose.py`
Expected: FAIL — `KeyError: 'migrate'` (and similar) on the Task 4 compose file.

- [ ] **Step 3: Write `Dockerfile`, `.dockerignore`, and extend `docker-compose.yml`** per the Interfaces block.

- [ ] **Step 4: Run the compose test**

Run: `uv run pytest -q tests/unit/test_compose.py` → `7 passed`.

- [ ] **Step 5: Build and start the stack**

Run: `docker compose up -d --build`
Expected: build succeeds (including the spaCy load check); then `docker compose ps -a` shows `postgres` Up (healthy), `migrate` Exited (0), `kb-guide-ingestor` and `kb-ticket-ingestor` Up. No container outside project `peopleshr-kb` changed.

- [ ] **Step 6: Check the migration and schema**

Run: `docker compose logs migrate`
Expected: contains `Running upgrade  -> 0001`.
Run: `docker compose exec postgres psql -U kb -d kb -c "\d kb_chunks"`
Expected: columns as in Task 4's `test_kb_chunks_columns` — including `embedding | vector(1024)` and `tsv | tsvector | … generated always as (to_tsvector('english'::regconfig, …)) stored` — and indexes `kb_chunks_embedding` (hnsw), `kb_chunks_tsv` (gin), `kb_chunks_filter` (partial, `WHERE is_active`).
Run: `docker compose exec postgres psql -U kb -d kb -c "SELECT code, name FROM modules"`
Expected: one row `ABS | Absence`.

- [ ] **Step 7: Check settings inside a container**

Run: `docker compose run --rm --entrypoint python kb-guide-ingestor -c "from kb_core.config import get_settings as g; s = g(); print(repr(s.openai_base_url), s.admin_ui_trusted_proxies, s.tz, s.guides_dir)"`
Expected: `None [] Asia/Colombo /kb/user-guides` (proves Compose passed the `.env` inline comments and empty values correctly).

- [ ] **Step 8: Check the serve logs and CLI stubs in containers**

Run: `docker compose logs kb-guide-ingestor kb-ticket-ingestor`
Expected: one JSON line each with `"msg": "scheduler started"`; guide jobs contain `guide_scan` with next run at `01:30:00+05:30`; ticket jobs contain `daily_sync` (`02:00:00+05:30`) and `monthly_cleanup` (`03:00:00+05:30` on day 1).
Run: `docker compose run --rm kb-guide-ingestor scan` → `scan: not implemented yet (Phase 2)`, exit 1.
Run: `docker compose run --rm kb-ticket-ingestor backfill` → `backfill is not enabled`, exit 1.

- [ ] **Step 9: Clean stop and idempotent restart** (Review Focus 3, 4)

Run (PowerShell): `Measure-Command { docker compose stop kb-guide-ingestor kb-ticket-ingestor }` (Git Bash: `time docker compose stop …`)
Expected: well under 10 seconds; `docker compose ps -a` shows both `Exited (0)`.
Run: `docker compose up -d` then `docker compose logs migrate --tail 20`
Expected: `migrate` exits 0 again with no new `Running upgrade` line after the first; both ingestors Up.

- [ ] **Step 10: Final gate**

Run: `uv run pytest -q` → all unit tests pass. `uv run pytest -q tests/integration` → `9 passed`. Lint gate → clean.

- [ ] **Step 11: Commit**

```bash
git add Dockerfile .dockerignore docker-compose.yml tests/unit/test_compose.py
git commit -m "build: Docker image and Compose stack for migrate and both ingestors"
```
