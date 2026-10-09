# Decisions

Choices made where `docs/design.md` is silent or ambiguous, each confirmed with the project owner.
Newest at the bottom. If a decision changes the spec itself, the spec is amended too.

| # | Date | Topic | Decision | Why |
| --- | --- | --- | --- | --- |
| 1 | 2026-10-07 | Repo root | Build at the root of `C:\projects\FRESHDESK-AUTO-RESPONSE_V1` (the `peopleshr-kb` root in the spec). Git on `main`, no remote; one commit per coherent change. | Owner confirmed this folder is the project. |
| 2 | 2026-10-07 | What goes in git | Project code and docs only. Guide PDFs and extracted images stay git-ignored (CLAUDE.md rule 8 unchanged). | Owner: "no require to commit documents". |
| 3 | 2026-10-07 | Tooling | uv manages dependencies (`pyproject.toml` + `uv.lock`) and a uv-managed Python 3.12 for local ruff/mypy/tests. Image base `python:3.12-slim`. | Host has Python 3.14 only; uv is installed. |
| 4 | 2026-10-07 | PDF parser licence | Use pymupdf4llm (AGPL-3.0) behind `PdfParser` for now; chunking reads only a parser-neutral document model so Docling can replace it with one new class. Licence stays an open question (§12) before production. | Owner accepted AGPL for now. |
| 5 | 2026-10-07 | OpenAI endpoint | `OPENAI_BASE_URL` empty → OpenAI's default endpoint; when set, passed to the client unchanged. | Owner: use the normal endpoint. |
| 6 | 2026-10-07 | Guide screenshots | Sent to the vision model without masking. Masking applies to ticket text only. | Guides are product documentation, not ticket data. Owner confirmed. |
| 7 | 2026-10-07 | Freshdesk rate | `FRESHDESK_CALLS_PER_MINUTE=30` as in the spec until the Freshdesk plan is known. | Owner confirmed. |
| 8 | 2026-10-07 | Full-text query | Parse with `websearch_to_tsquery`, then OR its terms; rank with `ts_rank_cd`. Spec §8 amended. | An all-words query built from a whole ticket would almost never match. |
| 9 | 2026-10-07 | Small sections | §4.3 rule 1 wins over rule 5: sibling sections are never merged; 150 tokens is a soft target; only heading-only sections are dropped. | Median section (~145 tokens) is below 150; merging would break "one section = one chunk". |
| 10 | 2026-10-07 | Token counting | tiktoken `cl100k_base`. | The encoding used by text-embedding-3 models. |
| 11 | 2026-10-07 | Integration-test DB | Compose `postgres` on `127.0.0.1:${POSTGRES_PORT:-5432}`; tests use a separate `kb_test` database migrated with Alembic. No testcontainers. | One Postgres for dev and tests; no extra tooling. |
| 12 | 2026-10-07 | Model check | At startup `models.retrieve` checks all three models exist. `guide_ingestor serve` also sends one 1×1-pixel image to `VISION_MODEL` to prove it accepts images. Tests use the fake adapter. | `models.retrieve` cannot show image support. |
| 13 | 2026-10-07 | Guide admin UI | New `kb-admin` container and build Phase 2b; full design in spec §4.7 and migration 0002. Single `Admin` account (default password from `.env`, forced change) changes guides and manages users; email users (`peopleshr.com`, `hsenidbiz.com`) view only; HTTPS from the company reverse proxy. | Owner requirement: a UI to upload and remove guides. |
| 14 | 2026-10-07 | Postgres host port | `.env.example` sets `POSTGRES_PORT=5433` (host port); Compose falls back to 5432 when unset. | 5432 is taken by another local project. |
| 15 | 2026-10-07 | Clean-up day | `CLEANUP_DAY_OF_MONTH` accepts 1–28. | The clean-up then runs in every month. |
| 16 | 2026-10-07 | Migrations | No downgrade: `downgrade()` raises. Tests reset by recreating the `kb_test` database. | KB rows are never deleted (CLAUDE.md rule 6). |
| 17 | 2026-10-07 | Compose entrypoints | Each app service uses `entrypoint: ["python", "-m", "<package>"]` and `command: ["serve"]`; `migrate` uses `entrypoint: ["alembic"]`, `command: ["upgrade", "head"]`. | Makes `docker compose run --rm kb-guide-ingestor scan` work as CLAUDE.md shows. |
| 18 | 2026-10-07 | Unbuilt CLI commands | They print `<command>: not implemented yet (Phase N)` to stderr and exit 1; `backfill` prints `backfill is not enabled` and exits 1 (permanent for now, spec §5.1). | Fail loudly rather than silently do nothing. |
| 19 | 2026-10-09 | .env comments | In `.env.example`, comments for keys with empty values sit on the line above, never after the `=`. | Docker Compose's env_file parser passes `KEY=   # comment` as the literal value (found in Phase 0 Task 5). |
