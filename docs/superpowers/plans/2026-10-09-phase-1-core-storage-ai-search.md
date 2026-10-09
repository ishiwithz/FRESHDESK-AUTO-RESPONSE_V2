# Phase 1 — Core Storage, AI Adapter, Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `kb_core` gains the OpenAI adapter (plus a deterministic fake), the `MaskedText` type with a masking hook, KB storage with the atomic version swap, and hybrid `search()` per spec §8 — all proven against real Postgres with fakes, no OpenAI calls.

**Architecture:** `kb_core/ai.py` defines the `AIClient` protocol and shared types; `kb_core/ai_openai.py` is the only module that imports `openai`. `kb_core/masking/` defines `MaskedText` (only maskers can create one) and a default masker that refuses until Phase 3. `kb_core/store.py` writes documents, chunks and run logs (never deletes, never commits — callers commit). `kb_core/search.py` masks → embeds → per-source vector + full-text candidates → RRF → spec §8 rules.

**Tech Stack:** Python 3.12 · psycopg 3 + pgvector · openai SDK (Responses API, embeddings, Batch, models) · httpx `MockTransport` for adapter tests · tiktoken `cl100k_base` · pytest · ruff · mypy strict.

**Spec:** `docs/design.md` §5.3 (distillation fields), §6 (`MaskedText`), §7 (schema, version swap rule), §8 (search), §9 (models). Phase scope: `docs/build-phases.md` → Phase 1. Decisions: `docs/decisions.md`. Rules: `CLAUDE.md`. Phase 0 follow-ups for Phase 1 are Task 1.

## Global Constraints

- **CLAUDE.md rule 2:** no ticket text reaches OpenAI unless masked. Every ticket-related adapter method (`embed_masked`, `distill`, `submit_distill_batch`) accepts only `MaskedText`; `search()` masks before embedding.
- **CLAUDE.md rule 6:** KB rows are never deleted. No `DELETE` statement anywhere in `kb_core/store.py` or `kb_core/search.py`.
- **One active record per `(source_type, source_id)`** (index `kb_documents_one_active`). Version swap (spec §7): insert new version `status='inactive'` with chunks `is_active=false`; then in ONE transaction: old → `inactive` with `status_reason='superseded'` + its chunks `is_active=false`, new → `active` + chunks `is_active=true`. Version numbers are `max(version)+1`, never reused.
- Embeddings: `EMBEDDING_MODEL` (`text-embedding-3-large`) with `dimensions=EMBEDDING_DIMENSIONS` (`1024`). The `kb_chunks.embedding_model` value is `f"{embedding_model}@{embedding_dimensions}"`, e.g. `text-embedding-3-large@1024`.
- Distillation output fields exactly (spec §5.3): `is_useful: bool, problem: str, cause: str|null, resolution_steps: list[str], module: str|null, category: str|null, guide_sections_mentioned: list[str]`.
- Search (spec §8): vector top **30** (cosine, `<=>`) + full-text top **30**; only `is_active` chunks; reciprocal rank fusion with **k = 60**; module filter widens to all modules when fewer than **3** results; error-message chunk first when the ticket contains one of its messages; linked guide sections added; ticket scope `TICKET_KB_SCOPE`; always `closed_at >= current_date - make_interval(years => TICKET_MAX_AGE_YEARS)`; `SET LOCAL hnsw.iterative_scan = relaxed_order` for filtered vector queries.
- Full-text query (decision 8): parse with `websearch_to_tsquery('english', …)`, join its terms with OR, rank with `ts_rank_cd`.
- **No OpenAI or Freshdesk calls in tests.** Adapter tests use `httpx.MockTransport`; every other test uses `tests/support/fake_ai.py`. A mock transport that receives an unexpected URL must raise.
- Only `kb_core/ai_openai.py` imports `openai`.
- Lint gate: `uv run ruff check . && uv run ruff format --check . && uv run mypy kb_core guide_ingestor ticket_ingestor admin_ui` (mypy strict).
- Tests: `uv run pytest -q` (unit) and `uv run pytest -q tests/integration` (Postgres at `127.0.0.1:5433`, already running as Compose project `peopleshr-kb`).
- Docker: only Compose project `peopleshr-kb`; never `down -v`, prune, or touch other containers. Check C: free space before any image build; stop below 5 GB. No image rebuild is needed in this phase.
- Commits: one per task; message ends with a blank line and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.env` or `.superpowers/`. Do not push.
- Windows host; run from the repo root with `uv run`.

## Decisions this plan makes (spec is silent)

Task 1 appends these to `docs/decisions.md` as rows 20–28, dated 2026-10-09:
20. **Masking gap (owner chose):** until Phase 3, the default masker raises `MaskingUnavailableError`, so `search()` refuses to run outside tests; tests inject a fake masker.
21. **OpenAI API:** Responses API for distillation and image descriptions; structured output via `text.format = {"type": "json_schema", "name": "ticket_distillation", "schema": …, "strict": true}` with a hand-written schema; Batch API endpoint `/v1/responses`, window `24h`.
22. **Embedding input limit:** each input is truncated to 8191 tokens (`cl100k_base`) before embedding; at most 64 inputs per embeddings request.
23. **Transactions:** store functions never call `commit()`; callers commit. Multi-statement operations run inside `conn.transaction()`; a version swap takes `pg_advisory_xact_lock(hashtext(source_type || ':' || source_id))` so concurrent publishes of one source serialise.
24. **Error-message match:** a line of an `error_messages` chunk matches when, after lower-casing, collapsing whitespace and stripping surrounding punctuation/quotes, it has ≥ 3 words and appears inside the equally normalised masked ticket text.
25. **Linked guides:** for the guide hits' documents, each `kb_document_links.target_code` maps to the active guide whose `source_id` starts with `target_code || '-'`; that guide's chunk nearest to the query is appended after the main guide hits (`via="linked"`), at most 1 per linked guide and 2 in total, never duplicating a hit.
26. **`same_company_first`:** the company's tickets fill the list first (fused ranking), then other companies' tickets fill the remaining slots; without `company_id` it behaves like `all`.
27. **Inputs:** empty or whitespace-only `ticket_text` returns an empty result without any AI call; `module_code` is stripped and upper-cased; guide vs ticket chunks are told apart by `chunk_type` (`'ticket'` vs the rest).
28. **Model check wiring:** `verify_models()` is built here but called from `serve` only when the services first need OpenAI (Phase 2 guide scan, Phase 4 ticket sync), so containers without a key keep running until then.

## Review Focus

1. A ticket whose text has no searchable words (only stop-words or punctuation, e.g. `"the and ??"`) → search returns vector-only results; no SQL error, no empty-tsquery failure (Task 8: `test_stopword_only_query`).
2. Ticket text full of tsquery syntax (`' : & | ! ( ) <-> \`) → no SQL error; ordinary results (Task 8: `test_query_with_tsquery_syntax`).
3. A very long ticket (a reply chain over the model's 8191-token limit) → embedding request truncated, not rejected by OpenAI (Task 4: `test_embed_truncates_long_input`).
4. Two runs publish a new version of the same source at the same moment → exactly one active version afterwards, no unique-violation crash (Task 7: `test_concurrent_publish_keeps_one_active`).
5. An empty or whitespace-only `ticket_text` → empty result, zero OpenAI calls (Task 8: `test_empty_text_returns_nothing_without_ai_calls`).

---

### Task 1: Phase 0 follow-ups and Phase 1 decisions

**Files:**
- Modify: `kb_core/db.py`, `kb_core/config.py`, `alembic.ini`, `docs/decisions.md`
- Test: `tests/unit/test_db_urls.py`, `tests/unit/test_config.py`, `tests/unit/test_alembic_paths.py` (new)

**Interfaces:**
- Consumes: Phase 0 `connect`, `Settings`.
- Produces: `connect()` closes the connection and re-raises if `register_vector` fails; `Settings.openai_base_url` is `None` or a valid `http(s)://host…` URL; `alembic.ini` works from any working directory.

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/test_db_urls.py
def test_connect_closes_connection_when_vector_registration_fails(monkeypatch) -> None:
    fake_conn = Mock()
    monkeypatch.setattr("kb_core.db.psycopg.connect", lambda *a, **k: fake_conn)
    monkeypatch.setattr("kb_core.db.register_vector", Mock(side_effect=RuntimeError("no vector")))
    with pytest.raises(RuntimeError, match="no vector"):
        connect("postgresql://kb:pw@h:5433/kb_test")
    fake_conn.close.assert_called_once()

# tests/unit/test_config.py  (uses the shared clean_env fixture)
@pytest.mark.parametrize("value", ["# regional endpoint later (Singapore project)", "eu.api.openai.com", "ftp://x"])
def test_openai_base_url_must_be_http_url(clean_env, monkeypatch, value) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", value)
    with pytest.raises(ValidationError, match="OPENAI_BASE_URL"):
        Settings(_env_file=None, database_url=URL)

def test_openai_base_url_accepts_https(clean_env, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://eu.api.openai.com/v1")
    assert Settings(_env_file=None, database_url=URL).openai_base_url == "https://eu.api.openai.com/v1"

# tests/unit/test_alembic_paths.py
def test_alembic_ini_resolves_from_any_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = Config(str(REPO / "alembic.ini"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0001"]
```

- [ ] **Step 2: Run to see them fail**

Run: `uv run pytest -q tests/unit/test_db_urls.py tests/unit/test_config.py tests/unit/test_alembic_paths.py`
Expected: FAIL — `close` not called; invalid URLs accepted; Alembic cannot find `migrations` from `tmp_path`.

- [ ] **Step 3: Implement**
- `connect`: wrap `register_vector(conn)` in `try/except BaseException: conn.close(); raise`.
- `Settings`: field validator on `openai_base_url` — `urllib.parse.urlparse`; scheme must be `http` or `https` and `netloc` non-empty; error text contains `OPENAI_BASE_URL`.
- `alembic.ini`: `script_location = %(here)s/migrations`, `prepend_sys_path = %(here)s`.
- Append decision rows 20–28 (text above) to `docs/decisions.md`.

- [ ] **Step 4: Run the tests** — same command → all pass. Full unit suite + lint gate → pass/clean. `uv run pytest -q tests/integration` → still 10 passed.

- [ ] **Step 5: Commit** — `fix: phase 0 follow-ups for db, base URL and alembic paths; record phase 1 decisions`

---

### Task 2: `MaskedText` and the masking hook

**Files:**
- Create: `kb_core/masking/__init__.py`, `kb_core/masking/types.py`, `tests/support/fake_masker.py`
- Test: `tests/unit/test_masking_types.py`

**Interfaces:**
- Consumes: nothing.
- Produces (re-exported from `kb_core.masking`):
  - `@dataclass(frozen=True, slots=True) class MaskedText` with field `text: str` (plus a private issuance-token field with a default, excluded from `repr`/`eq`, checked in `__post_init__`); constructing it directly raises `TypeError("MaskedText can only be issued by kb_core.masking")`.
  - `issue_masked_text(text: str) -> MaskedText` — the only way to create one; for masker implementations (Phase 3) and test fakes.
  - `class Masker(Protocol)` (`runtime_checkable`): `def mask(self, text: str) -> MaskedText: ...`
  - `class MaskingUnavailableError(RuntimeError)`.
  - `default_masker() -> Masker` — in this phase returns a masker whose `mask()` raises `MaskingUnavailableError("Masking is not available until Phase 3; search and ticket ingestion refuse to send unmasked text to OpenAI.")`.
  - `tests/support/fake_masker.py`: `class FakeMasker` implementing `Masker`: replaces every e-mail address (`[\w.+-]+@[\w-]+\.[\w.]+`) with `<EMAIL_1>`, `<EMAIL_2>`… (numbered in order of first appearance, same address → same placeholder) and records each input in `self.inputs: list[str]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_direct_construction_is_refused() -> None:
    with pytest.raises(TypeError, match="issued by kb_core.masking"):
        MaskedText("raw ticket text")

def test_issue_creates_masked_text() -> None:
    m = issue_masked_text("hello <EMAIL_1>")
    assert m.text == "hello <EMAIL_1>" and m == issue_masked_text("hello <EMAIL_1>")

def test_masked_text_is_immutable() -> None:
    with pytest.raises(FrozenInstanceError):
        issue_masked_text("x").text = "y"  # type: ignore[misc]

def test_default_masker_refuses_until_phase_3() -> None:
    with pytest.raises(MaskingUnavailableError, match="Phase 3"):
        default_masker().mask("leave balance")

def test_fake_masker_numbers_emails_consistently() -> None:
    fm = FakeMasker()
    out = fm.mask("a@x.com wrote to b@y.org; cc a@x.com")
    assert out.text == "<EMAIL_1> wrote to <EMAIL_2>; cc <EMAIL_1>"
    assert isinstance(fm, Masker) and fm.inputs == ["a@x.com wrote to b@y.org; cc a@x.com"]
```

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_masking_types.py` → collection error (`No module named 'kb_core.masking'`).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → 5 passed; full unit suite + lint gate clean.
- [ ] **Step 5: Commit** — `feat(masking): MaskedText type and masking hook (refuses until Phase 3)`

---

### Task 3: AI contract and deterministic fake

**Files:**
- Create: `kb_core/ai.py`, `tests/support/fake_ai.py`
- Test: `tests/unit/test_ai_contract.py`

**Interfaces:**
- Consumes: `MaskedText` (Task 2), `Settings`.
- Produces in `kb_core/ai.py`:
  - `class Distillation(pydantic.BaseModel)` with exactly the spec §5.3 fields (Global Constraints), `model_config = ConfigDict(extra="forbid", frozen=True)`.
  - `DISTILLATION_SCHEMA: dict[str, Any]` — exact copy:
    ```json
    {"type": "object", "additionalProperties": false,
     "required": ["is_useful", "problem", "cause", "resolution_steps", "module", "category", "guide_sections_mentioned"],
     "properties": {
       "is_useful": {"type": "boolean"},
       "problem": {"type": "string"},
       "cause": {"type": ["string", "null"]},
       "resolution_steps": {"type": "array", "items": {"type": "string"}},
       "module": {"type": ["string", "null"]},
       "category": {"type": ["string", "null"]},
       "guide_sections_mentioned": {"type": "array", "items": {"type": "string"}}}}
    ```
  - Errors: `class AIError(RuntimeError)`, `class ModelCheckError(AIError)`, `class BatchFailedError(AIError)`.
  - `type BatchResults = dict[str, Distillation | str]` (custom_id → result, or an error message).
  - `class AIClient(Protocol)` (`runtime_checkable`):
    - `embedding_model_id: str` (attribute/property; `f"{model}@{dims}"`)
    - `def embed_texts(self, texts: Sequence[str]) -> list[list[float]]` — guide text only
    - `def embed_masked(self, texts: Sequence[MaskedText]) -> list[list[float]]` — ticket text and search queries
    - `def distill(self, text: MaskedText, instructions: str) -> Distillation`
    - `def describe_image(self, png: bytes, context: str) -> str`
    - `def verify_models(self, *, probe_vision: bool = False) -> None`
    - `def submit_distill_batch(self, items: Mapping[str, MaskedText], instructions: str) -> str`
    - `def collect_distill_batch(self, batch_id: str) -> BatchResults | None` — `None` while not finished
  - `def get_ai_client(settings: Settings) -> AIClient` — imports `kb_core.ai_openai` lazily and returns `OpenAIClient(settings)` (Task 4 creates that module; until then this function is untested).
- Produces in `tests/support/fake_ai.py`: `class FakeAI` implementing `AIClient` with `dims: int = 1024` and `embedding_model_id = "fake-embedding@1024"`:
  - Embedding = feature hashing: tokens `re.findall(r"[a-z0-9]+", text.lower())`; each token adds `±1.0` at index `int.from_bytes(blake2b(token, digest_size=8)) % dims` (sign from the lowest bit of a second blake2b digest of `token + "#"`); L2-normalised; a text with no tokens → unit vector at index 0. Deterministic across processes (no `hash()`).
  - Records: `embed_text_inputs: list[str]`, `embed_masked_inputs: list[MaskedText]`, `distill_inputs`, `describe_inputs`, `verify_calls: int`; property `call_count` = total calls of every method.
  - `distill` returns `self.distill_result(text)` (constructor arg `Callable[[MaskedText], Distillation] | None`; default returns `Distillation(is_useful=True, problem=text.text[:200], cause=None, resolution_steps=[], module=None, category=None, guide_sections_mentioned=[])`).
  - `describe_image` → `f"fake description {sha256(png).hexdigest()[:8]}"`.
  - `submit_distill_batch` stores the items and returns `"fake-batch-1"`, `"fake-batch-2"`…; `collect_distill_batch` returns `{custom_id: self.distill(...)}` for that batch.

- [ ] **Step 1: Write the failing tests** `tests/unit/test_ai_contract.py`

```python
def test_fake_ai_satisfies_protocol() -> None:
    assert isinstance(FakeAI(), AIClient)

def test_fake_embeddings_are_deterministic_unit_vectors() -> None:
    a, b = FakeAI().embed_texts(["Leave balance"]), FakeAI().embed_texts(["Leave balance"])
    assert a == b and len(a[0]) == 1024 and math.isclose(math.hypot(*a[0]), 1.0)

def test_fake_embeddings_reflect_word_overlap() -> None:
    q, near, far = FakeAI().embed_texts(["leave balance not showing", "Leave Balance screen shows days", "Payroll tax report"])
    assert cosine(q, near) > cosine(q, far)

def test_embed_masked_records_only_masked_text() -> None:
    ai = FakeAI(); ai.embed_masked([issue_masked_text("x <EMAIL_1>")])
    assert ai.embed_masked_inputs[0].text == "x <EMAIL_1>" and ai.embed_text_inputs == []

def test_distillation_schema_is_strict() -> None:
    assert DISTILLATION_SCHEMA["additionalProperties"] is False
    assert set(DISTILLATION_SCHEMA["required"]) == set(DISTILLATION_SCHEMA["properties"]) == set(Distillation.model_fields)

def test_distillation_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        Distillation.model_validate({**VALID, "extra": 1})

def test_fake_batch_round_trip() -> None:
    ai = FakeAI(); bid = ai.submit_distill_batch({"t1": issue_masked_text("p")}, "instr")
    assert ai.collect_distill_batch(bid)["t1"].problem == "p"
```
(`cosine` is a small helper in the test; `VALID` is a complete valid field dict.)

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_ai_contract.py` → collection error.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → 7 passed; full unit suite + lint gate clean.
- [ ] **Step 5: Commit** — `feat(ai): AIClient contract, distillation schema and deterministic fake`

---

### Task 4: OpenAI adapter (`kb_core/ai_openai.py`)

**Files:**
- Create: `kb_core/ai_openai.py`
- Test: `tests/unit/test_ai_openai.py`

**Interfaces:**
- Consumes: `AIClient`, `Distillation`, `DISTILLATION_SCHEMA`, errors (Task 3); `MaskedText` (Task 2); `Settings.require("openai_api_key")`.
- Produces: `class OpenAIClient` implementing every `AIClient` method except the two batch methods (Task 5):
  - `__init__(self, settings: Settings, client: openai.OpenAI | None = None)` — default client `openai.OpenAI(api_key=settings.require("openai_api_key"), base_url=settings.openai_base_url)`.
  - Constants: `EMBEDDING_MAX_TOKENS = 8191`, `EMBEDDING_BATCH_SIZE = 64`, `PROBE_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")`.
  - Embeddings: `client.embeddings.create(model=settings.embedding_model, input=[...], dimensions=settings.embedding_dimensions)`; inputs truncated to `EMBEDDING_MAX_TOKENS` tokens with tiktoken `cl100k_base`; at most `EMBEDDING_BATCH_SIZE` per request; results ordered by each item's `index`; any vector whose length ≠ `embedding_dimensions` raises `AIError`. `embed_masked` uses the same path with `[m.text for m in texts]`.
  - `distill`: `client.responses.create(model=settings.llm_model, instructions=instructions, input=text.text, text={"format": {"type": "json_schema", "name": "ticket_distillation", "schema": DISTILLATION_SCHEMA, "strict": True}})`; parse `response.output_text` as JSON → `Distillation.model_validate`; invalid JSON or validation error → `AIError` (message names the model, never includes the ticket text).
  - `describe_image`: `client.responses.create(model=settings.vision_model, input=[{"role": "user", "content": [{"type": "input_text", "text": context}, {"type": "input_image", "image_url": "data:image/png;base64,<b64>"}]}])` → `output_text.strip()`.
  - `verify_models(*, probe_vision=False)`: `client.models.retrieve(name)` for each distinct name among embedding / LLM / vision model; `openai.NotFoundError` → `ModelCheckError` naming the env key, e.g. `"LLM_MODEL 'gpt-x' was not found in the OpenAI account"`. With `probe_vision=True`, `describe_image(PROBE_PNG, "Describe this image in one word.")`; `openai.BadRequestError` → `ModelCheckError("VISION_MODEL '<name>' does not accept images")`.
  - Logs (structured `extra`): `ai_call` with `operation`, `model`, `items` — never the text.

Test harness: `make_client(handler) -> OpenAIClient` building `openai.OpenAI(api_key="test-key", base_url="https://api.test/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler)))` with test `Settings`; handlers record `request.url.path` and `json.loads(request.content)` and raise `AssertionError` on any unexpected path.

- [ ] **Step 1: Write the failing tests** (`tests/unit/test_ai_openai.py`):
  - `test_embed_texts_sends_model_and_dimensions`: body has `model == "text-embedding-3-large"`, `dimensions == 1024`; returns vectors in `index` order even when the mock replies out of order.
  - `test_embed_batches_at_64`: 130 inputs → 3 requests of 64, 64, 2.
  - `test_embed_truncates_long_input` (Review Focus 3): a 9 000-token input → sent input encodes to exactly 8191 `cl100k_base` tokens.
  - `test_embed_rejects_wrong_dimension`: mock returns 3-dim vectors → `AIError`.
  - `test_embed_masked_sends_masked_text_only`: request input equals `["hi <EMAIL_1>"]`.
  - `test_distill_uses_strict_json_schema`: path `/v1/responses`; body `model == "gpt-6-luna"`, `instructions`, `input`, and `text.format == {"type": "json_schema", "name": "ticket_distillation", "schema": DISTILLATION_SCHEMA, "strict": True}`; returns the parsed `Distillation`.
  - `test_distill_invalid_output_raises_without_leaking_text`: mock output `"not json"` → `AIError` whose message does not contain the input text.
  - `test_describe_image_sends_data_url`: content holds `input_text` then `input_image` whose `image_url` starts with `data:image/png;base64,`.
  - `test_verify_models_reports_missing_model_by_env_key`: `/v1/models/gpt-6-luna` → 404 → `ModelCheckError` containing `LLM_MODEL`; each distinct model retrieved once.
  - `test_verify_models_vision_probe`: `probe_vision=True` and `/v1/responses` → 400 → `ModelCheckError` containing `VISION_MODEL`.
  - `test_client_requires_api_key`: `OpenAIClient(settings_without_key)` → `MissingSettingError` mentioning `OPENAI_API_KEY`.
  - `test_get_ai_client_returns_openai_client`: `isinstance(get_ai_client(settings_with_key), OpenAIClient)` and satisfies `AIClient`.

Mock response bodies follow the OpenAI shapes: embeddings `{"object": "list", "data": [{"object": "embedding", "index": i, "embedding": [...]}], "model": "...", "usage": {"prompt_tokens": 1, "total_tokens": 1}}`; responses `{"id": "resp_1", "object": "response", "created_at": 0, "model": "...", "status": "completed", "output": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "<TEXT>", "annotations": []}]}], ...}` (fill required fields the installed SDK version needs; keep a single helper `responses_body(text)`).

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_ai_openai.py` → collection error.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → 12 passed; full unit suite + lint gate clean. Confirm with `rg -l "import openai|from openai" kb_core` that only `kb_core/ai_openai.py` imports it.
- [ ] **Step 5: Commit** — `feat(ai): OpenAI adapter for embeddings, distillation, image descriptions and model checks`

---

### Task 5: Batch API helper

**Files:**
- Modify: `kb_core/ai_openai.py`
- Test: `tests/unit/test_ai_batch.py`

**Interfaces:**
- Consumes: `OpenAIClient` (Task 4), `BatchResults`, `BatchFailedError` (Task 3).
- Produces on `OpenAIClient`:
  - `submit_distill_batch(self, items: Mapping[str, MaskedText], instructions: str) -> str` — builds one JSONL line per item: `{"custom_id": <id>, "method": "POST", "url": "/v1/responses", "body": <exactly the distill request body>}` (share one private `_distill_body(text, instructions)` with `distill`); uploads with `client.files.create(file=("distill.jsonl", data, "application/jsonl"), purpose="batch")`; `client.batches.create(input_file_id=…, endpoint="/v1/responses", completion_window="24h")`; returns the batch id. Empty `items` → `ValueError`.
  - `collect_distill_batch(self, batch_id: str) -> BatchResults | None` — `client.batches.retrieve`; status `validating | in_progress | finalizing` → `None`; `failed | expired | cancelling | cancelled` → `BatchFailedError` with the status; `completed` → read `output_file_id` content (one JSON line per item: `response.status_code`, `response.body` = a Responses object) → `Distillation` per `custom_id`; a line with a non-200 status, an `error`, or an unparsable body → error message string for that `custom_id`; lines in `error_file_id` (if any) → error strings too.

- [ ] **Step 1: Write the failing tests** (`tests/unit/test_ai_batch.py`, same MockTransport harness as Task 4):
  - `test_submit_uploads_jsonl_and_creates_batch`: the uploaded file has one line per item with `custom_id`, `method == "POST"`, `url == "/v1/responses"`, and `body` equal to the body `distill` sends; batch create body has `endpoint == "/v1/responses"`, `completion_window == "24h"`; returns the mocked id.
  - `test_submit_rejects_empty_batch` → `ValueError`.
  - `test_collect_returns_none_while_running` for each of `validating`, `in_progress`, `finalizing`.
  - `test_collect_raises_on_failed_batch` for `failed`, `expired`, `cancelled`.
  - `test_collect_parses_results_and_per_item_errors`: output file with one good line and one `status_code: 400` line, plus an error file line → `{"t1": Distillation, "t2": "<error text>", "t3": "<error text>"}`.

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_ai_batch.py` → `AttributeError`/failures.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → all pass; full unit suite + lint gate clean.
- [ ] **Step 5: Commit** — `feat(ai): Batch API helper for ticket distillation`

---

### Task 6: Store — run and item logging

**Files:**
- Create: `kb_core/store.py`
- Test: `tests/integration/test_store_runs.py`

**Interfaces:**
- Consumes: `kb_core.db.connect` connections (dict rows).
- Produces in `kb_core/store.py` (all take `conn: psycopg.Connection[dict[str, Any]]` first; none commit):
  - `type RunStatus = Literal["running", "succeeded", "failed"]`
  - `type ItemOutcome = Literal["indexed", "unchanged", "skipped", "held", "inactivated", "failed"]`
  - `start_run(conn, service: Literal["guide", "ticket"], mode: Literal["scan", "daily", "day", "cleanup", "backfill"]) -> int`
  - `finish_run(conn, run_id: int, status: Literal["succeeded", "failed"], stats: Mapping[str, Any], error: str | None = None) -> None` — sets `finished_at = now()`.
  - `record_item(conn, run_id: int, source_type: Literal["guide", "ticket"], source_id: str, outcome: ItemOutcome, detail: str | None = None) -> None` — upsert on the primary key (a later outcome for the same item in the same run replaces the earlier one).

- [ ] **Step 1: Write the failing tests** (`tests/integration/test_store_runs.py`, using the `db` fixture):
  - `test_run_lifecycle`: `start_run` → row with `status == "running"`, `finished_at IS NULL`; `finish_run(..., "succeeded", {"indexed": 3})` → status, `stats == {"indexed": 3}`, `finished_at` not null.
  - `test_failed_run_keeps_error`: `finish_run(..., "failed", {}, "boom")` → `error == "boom"`.
  - `test_record_item_upserts`: record `("ticket", "123", "failed", "timeout")` then `("ticket", "123", "indexed")` in one run → one row, outcome `indexed`, detail `NULL`.

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/integration/test_store_runs.py` → collection error.
- [ ] **Step 3: Implement** per Interfaces (parameterised SQL only; JSON via `psycopg.types.json.Jsonb`).
- [ ] **Step 4: Run tests** → 3 passed; full integration + unit suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(store): ingestion run and item logging`

---

### Task 7: Store — documents, chunks and the version swap

**Files:**
- Modify: `kb_core/store.py`
- Test: `tests/integration/test_store_versions.py`, `tests/unit/test_store_static.py`

**Interfaces:**
- Consumes: Task 6 module; the `db` / `migrated_dsn` fixtures.
- Produces in `kb_core/store.py`:
  - `type StatusReason = Literal["reopened", "merged", "spam", "deleted", "age_limit", "not_useful", "leak_check", "superseded", "file_removed"]`
  - `@dataclass(frozen=True) class NewDocument`: `source_type: Literal["guide", "ticket"]`, `source_id: str`, `title: str`, `content_hash: str`, `module_code: str | None = None`, `company_id: int | None = None`, `metadata: Mapping[str, Any] = field(default_factory=dict)`
  - `@dataclass(frozen=True) class NewChunk`: `chunk_index: int`, `chunk_type: Literal["section", "error_messages", "table_rows", "ticket"]`, `embed_text: str`, `content: str`, `embedding: Sequence[float]`, `heading_path: str | None = None`, `section_number: str | None = None`, `page_from: int | None = None`, `page_to: int | None = None`, `module_code: str | None = None`, `company_id: int | None = None`, `closed_at: date | None = None`, `metadata: Mapping[str, Any] = field(default_factory=dict)`
  - `@dataclass(frozen=True) class ActiveDocument`: `id: UUID`, `version: int`, `content_hash: str`
  - `get_active(conn, source_type, source_id) -> ActiveDocument | None`
  - `publish_version(conn, doc: NewDocument, chunks: Sequence[NewChunk], embedding_model: str) -> UUID` — inside one `conn.transaction()`: take the per-source advisory lock (decision 23); insert the document with `version = max+1`, `status='inactive'`; insert chunks with `is_active=false` and `embedding_model`; then old active → `inactive`/`superseded` + chunks inactive; new → `active` (`status_reason = NULL`) + chunks active; `updated_at = now()` on every changed document. Returns the new id.
  - `record_non_indexed(conn, doc: NewDocument, status: Literal["skipped", "held"], reason: StatusReason) -> UUID` — next version number, no chunks; does not touch the active version.
  - `inactivate(conn, source_type, source_id, reason: StatusReason) -> bool` — active document → `inactive` with `reason`, its chunks `is_active=false`; `False` when there was no active document.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_store_static.py` (rule 6):
```python
def test_store_and_search_never_delete() -> None:
    for name in ["kb_core/store.py", "kb_core/search.py"]:
        path = REPO / name
        if path.exists():
            assert not re.search(r"\bDELETE\b", path.read_text(), re.IGNORECASE), name
```

`tests/integration/test_store_versions.py` (FakeAI embeddings; `MODEL = "text-embedding-3-large@1024"`):
- `test_first_publish_is_version_1_active`: chunks active with `embedding_model == MODEL`; `get_active` returns version 1 and the hash.
- `test_second_publish_swaps_atomically`: v2 active, v1 `inactive`/`superseded`, v1 chunks inactive, v2 chunks active; exactly one active row for the source.
- `test_failed_publish_leaves_old_version_active`: publishing chunks whose embedding has 3 dimensions raises; afterwards v1 is still active with active chunks and no v2 row exists.
- `test_version_numbers_never_reused`: publish v1, `inactivate(..., "file_removed")`, publish again → version 2.
- `test_inactivate_marks_reason_and_chunks`: returns `True`; status `inactive`, reason as given, chunks inactive; second call returns `False`; row counts in `kb_documents` and `kb_chunks` unchanged (nothing deleted).
- `test_record_non_indexed_keeps_active_version`: with v1 active, `record_non_indexed(..., "held", "leak_check")` → new row version 2 `held`, v1 still active.
- `test_concurrent_publish_keeps_one_active` (Review Focus 4): two separate `connect(migrated_dsn)` connections in two threads each `publish_version` the same new `source_id` (zero chunks) and commit; afterwards exactly one active row, versions `{1, 2}`, no exception in either thread. (Committed rows stay in `kb_test`; zero chunks keep them out of search tests.)

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_store_static.py tests/integration/test_store_versions.py` → import errors.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → all pass; full unit + integration suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(store): document versions with atomic swap, inactivation and non-indexed records`

---

### Task 8: Search pipeline

**Files:**
- Create: `kb_core/search.py`, `tests/integration/search_corpus.py`
- Test: `tests/unit/test_rrf.py`, `tests/integration/test_search.py`

**Interfaces:**
- Consumes: `AIClient`/`get_ai_client` (Task 3), `Masker`/`default_masker` (Task 2), `publish_version`/`NewDocument`/`NewChunk` (Task 7), `connect`, `get_settings`.
- Produces in `kb_core/search.py`:
  - `RRF_K = 60`, `CANDIDATES = 30`, `MIN_RESULTS = 3`
  - `@dataclass(frozen=True) class ImageRef`: `image_hash: str`, `kind: str`, `file_path: str`, `position: int`
  - `@dataclass(frozen=True) class Hit`: `chunk_id: UUID`, `document_id: UUID`, `source_id: str`, `title: str`, `heading_path: str | None`, `chunk_type: str`, `content: str`, `score: float`, `images: tuple[ImageRef, ...]`, `closed_at: date | None`, `company_id: int | None`, `via: Literal["hybrid", "error_message", "linked"] = "hybrid"`
  - `@dataclass(frozen=True) class SearchResult`: `guides: list[Hit]`, `tickets: list[Hit]`
  - `rrf(ranked: Sequence[Sequence[UUID]], k: int = RRF_K) -> list[tuple[UUID, float]]` — score = Σ `1 / (k + rank)` with rank starting at 1; sorted by score descending, ties by first appearance.
  - `search(ticket_text: str, company_id: int | None, module_code: str | None, k_guides: int = 5, k_tickets: int = 5, *, conn: psycopg.Connection[dict[str, Any]] | None = None, ai: AIClient | None = None, masker: Masker | None = None, settings: Settings | None = None) -> SearchResult` — the spec §8 signature plus injectable dependencies (defaults: own `connect()` closed afterwards, `get_ai_client(settings)`, `default_masker()`, `get_settings()`).
  - Pipeline in this task: empty/whitespace text → `SearchResult([], [])` with no masker or AI call; `masked = masker.mask(ticket_text)`; `qvec = ai.embed_masked([masked])[0]`; all queries for one search run inside one `conn.transaction()` that first executes `SET LOCAL hnsw.iterative_scan = relaxed_order`; per source: vector list = `WITH c AS MATERIALIZED (SELECT … , embedding <=> %(q)s AS distance FROM kb_chunks … WHERE <filters> ORDER BY distance LIMIT 30) SELECT * FROM c ORDER BY distance`; full-text list = top 30 by `ts_rank_cd(tsv, query)` where `query = to_tsquery('english', replace(websearch_to_tsquery('english', %(t)s)::text, ' & ', ' | '))`, skipped when `numnode(websearch_to_tsquery('english', %(t)s)) = 0`; fuse with `rrf`; take top `k`; load document title/source_id and `kb_chunk_images ⋈ kb_images` (ordered by `position`) for the returned chunks.
  - In this task `module_code` is accepted but not yet applied, and tickets always use the `all` scope; Task 9 adds both.
  - Filters in this task: guides `is_active AND chunk_type <> 'ticket'`; tickets `is_active AND chunk_type = 'ticket' AND closed_at >= current_date - make_interval(years => %(years)s)` with `TICKET_KB_SCOPE` = `all` behaviour (Task 9 adds the other scopes, module filter, boost and links).
- Produces in `tests/integration/search_corpus.py`: `seed_corpus(conn, ai: FakeAI) -> dict[str, UUID]` (name → chunk id) publishing via `publish_version` with FakeAI embeddings:
  - Guide `HBS-HRM-ABS-UGD.pdf` (module `ABS`, title `Absence`): sections `"3.3.1 Leave Application"` (content about applying for leave, approval workflow), `"3.4 Leave Balance"` (content: `"The Leave Balance screen shows remaining leave days per leave type."`), an `error_messages` chunk `"Appendix A > Leave Application"` whose content lines include `"Leave balance is insufficient for the selected leave type."` and `"From date cannot be later than To date."`.
  - Guide `HBS-HRM-PAY-UGD.pdf` (module `PAY`): one section about payroll tax reports.
  - Guide `HBS-HRM-SOL-UGD.pdf` (module `SOL`): one section `"2.1 Eligibility Configuration"`.
  - A superseded guide version (publish ABS twice with different hashes so v1 chunks are inactive; v1 contains a unique word `zebracorn`).
  - Tickets (`chunk_type='ticket'`, `module_code='ABS'`): `T-42-recent` (company 42, closed 30 days ago, "leave balance not updated after approval"), `T-7-recent` (company 7, closed 10 days ago, "leave balance wrong for casual leave"), `T-42-old` (company 42, closed 5 years + 1 day ago — compute in SQL as `current_date - make_interval(years => 5) - 1`), `T-42-edge` (company 42, closed 5 years − 1 day ago).

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_rrf.py`:
```python
def test_rrf_scores_and_order() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    out = rrf([[a, b], [b, c]])
    assert [x for x, _ in out] == [b, a, c]
    assert math.isclose(dict(out)[b], 1 / 62 + 1 / 61) and math.isclose(dict(out)[a], 1 / 61)
```

`tests/integration/test_search.py` (fixtures: `db`, `FakeAI()`, `FakeMasker()`, corpus seeded per test; call `search(..., conn=db, ai=ai, masker=masker, settings=s)`):
- `test_guide_hybrid_finds_relevant_section`: `"leave balance not showing"` → first guide hit heading contains `Leave Balance`; `via == "hybrid"`; `score > 0`.
- `test_inactive_chunks_never_returned`: `"zebracorn"` → no hit contains `zebracorn`.
- `test_hit_carries_document_and_images`: after inserting one `kb_images` row and a `kb_chunk_images` link for the Leave Balance chunk, that hit has `source_id == "HBS-HRM-ABS-UGD.pdf"`, `title == "Absence"` and one `ImageRef`.
- `test_tickets_returned_with_closed_at`: ticket hits have `source_id` like `T-…`, `closed_at` set; `T-42-old` absent.
- `test_search_masks_before_embedding`: text `"jane@example.com says leave balance wrong"` → `masker.inputs == [text]`, `ai.embed_masked_inputs[0].text` has `<EMAIL_1>` and no `jane@`, `ai.embed_text_inputs == []`.
- `test_search_refuses_without_real_masker`: `masker=None` (default) → `MaskingUnavailableError`; `ai.call_count == 0`.
- `test_empty_text_returns_nothing_without_ai_calls` (Review Focus 5): `""` and `"   "` → `SearchResult([], [])`; `ai.call_count == 0`; `masker.inputs == []`.
- `test_stopword_only_query` (Review Focus 1): `"the and ??"` → no exception; returns hits (vector list only).
- `test_query_with_tsquery_syntax` (Review Focus 2): `"leave' : & | ! ( ) <-> \\ balance"` → no exception; Leave Balance section in guide hits.
- `test_k_limits`: `k_guides=1, k_tickets=1` → at most one of each.

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_rrf.py tests/integration/test_search.py` → import errors.
- [ ] **Step 3: Implement** per Interfaces (parameterised SQL only; vectors passed as `numpy` arrays or `pgvector.Vector`).
- [ ] **Step 4: Run tests** → all pass; full unit + integration suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(search): hybrid vector + full-text search with RRF`

---

### Task 9: Search rules — module widening, error boost, linked guides, ticket scope

**Files:**
- Modify: `kb_core/search.py`, `tests/integration/search_corpus.py`
- Test: `tests/unit/test_error_messages.py`, `tests/integration/test_search_rules.py`

**Interfaces:**
- Consumes: Task 8 module and corpus.
- Produces in `kb_core/search.py`:
  - `normalise(text: str) -> str` — lower-case, collapse whitespace, strip surrounding punctuation and quotes from each line (decision 24).
  - `matching_message_lines(chunk_content: str, ticket_text: str) -> list[str]` — the chunk's lines (normalised) with ≥ 3 words that appear in the normalised ticket text, longest first.
  - Module filter: `module_code` stripped and upper-cased; guides and tickets each searched with `module_code = %(module)s`; if that source's fused result has fewer than `MIN_RESULTS` (3) chunks, that source is searched again without the module filter.
  - Error boost: every active `error_messages` chunk with at least one matching line (against `masked.text`) is placed first in `guides` (most matched characters first) with `via="error_message"`, removed from its hybrid position if present; then hybrid hits fill up to `k_guides` total.
  - Error-boosted hits keep their fused score if they were hybrid candidates, else `score = 0.0`.
  - Linked guides (decision 25): appended after the `k_guides` hits; `via="linked"`; `score` = 0.0.
  - Ticket scope from `settings.ticket_kb_scope`: `same_company` — `company_id is None` → no tickets, else `company_id = %(company)s`; `same_company_first` (decision 26); `all` — no company filter. The age filter applies in every mode.
- Corpus additions: a `kb_document_links` row from the ABS guide document to `target_code = "HBS-HRM-SOL"` with `link_text = "Refer to the Document HBS-HRM-SOL (Eligibility Configurator)"`.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_error_messages.py`:
```python
def test_match_ignores_case_spacing_and_quotes() -> None:
    content = "Leave balance is insufficient for the selected leave type.\nInvalid."
    ticket = 'Client sees "LEAVE  balance is insufficient for the selected leave type" when applying'
    assert matching_message_lines(content, ticket) == ["leave balance is insufficient for the selected leave type"]

def test_short_lines_never_match() -> None:
    assert matching_message_lines("Invalid.\nSaved", "invalid saved") == []

def test_partial_message_does_not_match() -> None:
    assert matching_message_lines("From date cannot be later than To date.", "from date cannot be") == []
```

`tests/integration/test_search_rules.py`:
- `test_module_filter_keeps_module`: `module_code="ABS"` → all guide hits from `HBS-HRM-ABS-UGD.pdf`.
- `test_module_filter_widens_when_too_few`: `module_code="sol"` (lower-case on purpose) → the SOL guide has 1 chunk < 3, so guide hits also include other modules; `module_code="XYZ"` → hits from all modules.
- `test_error_message_chunk_first`: ticket `'Error: "Leave balance is insufficient for the selected leave type" on submit'` → `guides[0].chunk_type == "error_messages"`, `via == "error_message"`, and it appears once.
- `test_linked_guide_section_appended`: `"leave application approval workflow"` with `k_guides=2` (no word overlaps the SOL section, so it is not a hybrid hit) → `len(guides) == 3`, last hit `via == "linked"` from `HBS-HRM-SOL-UGD.pdf`; no duplicate chunk ids.
- `test_scope_same_company`: settings scope `same_company`, `company_id=42` → only company-42 tickets (`T-42-recent`, `T-42-edge`); `company_id=None` → `tickets == []`.
- `test_scope_same_company_first`: `company_id=7`, `k_tickets=3` → `T-7-recent` first, then company-42 tickets.
- `test_scope_all`: `company_id=None` → tickets from both companies.
- `test_five_year_limit_boundary`: in every scope, `T-42-old` (5 years + 1 day) never appears and `T-42-edge` (5 years − 1 day) can appear.

- [ ] **Step 2: Run to see them fail** — `uv run pytest -q tests/unit/test_error_messages.py tests/integration/test_search_rules.py` → failures/import errors.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → all pass; full unit + integration suites + lint gate pass.
- [ ] **Step 5: Commit** — `feat(search): module widening, error-message boost, linked guides and ticket scope`
