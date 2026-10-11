# Phase 3 — Personal-Data Masking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the refusing default masker with a real five-layer masker, so that `search()` works on real
text and the reply demo can draft from masked tickets. Draft placeholders are filled back in locally.

**Architecture:**
- **Detection.** Each layer finds `Span`s in the text:
  1. known Freshdesk values;
  2. common patterns, one module each;
  3. per-client regexes;
  4. names (Presidio + spaCy `en_core_web_lg`, plus a salutation rule);
  5. a catch-all for runs of 8 or more digits.
- **Resolution.** One engine resolves overlaps, drops allow-listed spans and writes numbered placeholders.
- **Session.** A `MaskSession` keeps the numbering consistent across every part of one ticket. It holds the
  placeholder→original mapping **in memory only**, used by `unmask()` for the reply demo, and runs the leak
  check over LLM output.

**Tech Stack:** Python 3.12, presidio-analyzer 2.2, spaCy 3.8 + `en_core_web_lg` 3.8.0 (already installed in
`.venv`), psycopg 3, pytest, ruff, mypy strict, uv.

**Spec:** `docs/design.md` §6 (masking), §8 step 1 (search masks first), §11 (pattern and leak tests);
`docs/build-phases.md` Phase 3; `docs/decisions.md` rows 20 and 33. Owner decisions of 2026-10-11 (lean scope
for the 14 Oct demo):
- names are filled back in locally after drafting;
- the mapping is kept in memory only, never stored, logged or sent.

## Global Constraints

- **Hard rule 2: mask before OpenAI.**
  - No ticket text reaches OpenAI or the DB unless it went through `kb_core.masking`.
  - Ticket-related AI adapter methods accept only `MaskedText`.
- **Placeholders, verbatim:** `<PERSON_1>`, `<EMAIL_1>`, `<PHONE_1>`, `<NATIONAL_ID_1>`, `<EMPLOYEE_ID_1>`,
  `<AMOUNT_1>`, `<COMPANY_1>`, `<DOB_1>`, `<NUMBER_1>`. The numbering is consistent within one ticket
  (session).
- **The mapping is never stored, logged or sent.** It lives only in a `MaskSession` object. Log lines name
  kinds and counts, never values.
- **Layer order (spec §6):**
  1. known Freshdesk values (exact, case-insensitive);
  2. common patterns;
  3. per-client patterns;
  4. names (Presidio + spaCy `en_core_web_lg`);
  5. catch-all for any run of ≥ 8 digits not on the allow-list.
- **Country-specific formats are not built** (decision 33). Separator IDs must still be masked by the common
  ID and phone patterns: Brunei IC `01-234567`, SSS `12-3456789-0`, TIN `123-456-789-000`, Pag-IBIG
  `1234-5678-9012`, NPWP `12.345.678.9-012.345`.
- **Money:** an amount with a currency (LKR/Rs, BDT/Tk, BND/B$, PHP/₱, IDR/Rp, MVR/Rf, USD/$) or near a pay
  word (salary, basic, allowance).
- **One module per pattern**, each with `VERIFIED = False` until it is confirmed against real samples.
- **Allow-list (never masked):**
  - PeoplesHR module names, guide headings and bold UI terms (built from the DB);
  - the hand-kept `kb_core/masking/allowlist.txt`.

  It applies to layers 2–5, never to layer 1.
- **Fixtures are synthetic only** (hard rule 7). Never connect to the machine's PostgreSQL on 5432; the test
  DB is 127.0.0.1:5433. Never call OpenAI or Freshdesk from tests.
- **Gates:** `uv run --offline ruff check . && uv run --offline ruff format --check . && uv run --offline mypy
  kb_core guide_ingestor ticket_ingestor admin_ui`; `uv run --offline pytest -q`; `uv run --offline pytest
  -q tests/integration`.

## Review Focus

1. **Product terms that look like names or IDs** ("Grace Period", "Leave Balance", "Cost Centre", a 9-digit
   company registration printed in a guide heading) stay unmasked. A lone first name like "Grace" in ordinary
   text is still masked → Task 1 (`Allowlist.covers`) and Task 4 (leak test `keep` values).
2. **Typography from e-mail clients:** non-breaking spaces, curly quotes, en dashes and `\r\n` inside phones,
   amounts and IDs ("Rs. 85,000" with a NBSP, "077–123 4567" with an en dash) are still masked → Task 2.
3. **Overlapping detections:**
   - a name inside an e-mail address;
   - a phone inside a longer digit run;
   - a known value that Presidio also finds.

   Each produces exactly one placeholder with no nested or broken `<…>` → Task 1 (`resolve`).
4. **Text that already contains placeholders** (re-masking masked text, or LLM output):
   - existing `<KIND_N>` tokens stay intact and are never re-masked;
   - new numbers do not collide with them in a session → Task 1.
5. **Long or empty input:** a 20,000-character e-mail thread masks in under 5 s after the model has loaded,
   and an empty or whitespace-only text returns unchanged → Task 4.

---

### Task 1: MaskedText hardening, span engine, allow-list type

**Files:**
- Modify: `kb_core/masking/types.py` (MaskedText cannot be forged with `dataclasses.replace`)
- Create: `kb_core/masking/engine.py`, `kb_core/masking/allowlist.py`
- Test: `tests/unit/test_masking_types.py` (extend), `tests/unit/test_masking_engine.py`, `tests/unit/test_masking_allowlist.py`

**Interfaces:**
- Produces (engine.py):
  - `type Kind = Literal["PERSON","EMAIL","PHONE","NATIONAL_ID","EMPLOYEE_ID","AMOUNT","COMPANY","DOB","NUMBER"]`
  - `@dataclass(frozen=True) class Span: start: int; end: int; kind: Kind; layer: int`
  - `PLACEHOLDER_RE: re.Pattern[str]`, which matches `<KIND_N>` for every Kind
  - `def resolve(spans: Iterable[Span], text: str) -> list[Span]`. It returns non-overlapping spans sorted by
    start and drops any span that touches an existing placeholder. On overlap, the lower layer wins, then the
    longer span, then the earlier start.
  - `class Numbering` with:
    - `placeholder(kind: Kind, value: str) -> str`
    - `mapping: Mapping[str, str]` (a read-only view, placeholder → first surface form)
    - `reserve(text: str) -> None`, which marks the `<KIND_N>` already present in the text as used
  - `def apply(text: str, spans: Sequence[Span], numbering: Numbering) -> str`
- Produces (allowlist.py):
  - `class Allowlist` with:
    - `from_terms(terms: Iterable[str]) -> Allowlist` (classmethod)
    - `covers(text: str, span: Span) -> bool`
    - `__len__`
  - `def file_terms(path: Path = ALLOWLIST_FILE) -> list[str]`
  - `ALLOWLIST_FILE = Path(kb_core.masking.__file__).parent / "allowlist.txt"`

**Value normalisation for numbering:**
- casefold and collapse whitespace;
- PHONE: digits only;
- PERSON: a value whose words are all contained in an already-numbered PERSON value reuses that number.

- [ ] **Step 1: Write the failing tests**

```python
def test_replace_cannot_forge_masked_text():
    m = issue_masked_text("<EMAIL_1>")
    with pytest.raises(TypeError):
        dataclasses.replace(m, text="raw secret")

def test_overlap_lower_layer_then_longer_wins():
    text = "mail nimal.perera@example.com now"
    spans = [Span(5, 29, "EMAIL", 2), Span(5, 16, "PERSON", 4)]
    assert resolve(spans, text) == [Span(5, 29, "EMAIL", 2)]
    assert resolve([Span(0, 12, "NUMBER", 5), Span(0, 10, "PHONE", 2)], "0771234567123") == [Span(0, 10, "PHONE", 2)]

def test_numbering_is_consistent_and_person_parts_reuse():
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal Perera") == "<PERSON_1>"
    assert n.placeholder("PERSON", "nimal") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Kasun Silva") == "<PERSON_2>"
    assert n.placeholder("PHONE", "+94 77 123 4567") == n.placeholder("PHONE", "+94771234567") == "<PHONE_1>"
    assert n.mapping["<PERSON_1>"] == "Nimal Perera"

def test_existing_placeholders_are_kept_and_reserved():
    n = Numbering(); n.reserve("Hi <PERSON_1>")
    assert n.placeholder("PERSON", "Kasun") == "<PERSON_2>"
    assert resolve([Span(3, 13, "PERSON", 4)], "Hi <PERSON_1>") == []

def test_allowlist_covers_only_inside_a_term_occurrence():
    al = Allowlist.from_terms(["Grace Period", "Leave Balance"])
    t1 = "Set the Grace Period to 3"
    assert al.covers(t1, Span(8, 13, "PERSON", 4))          # "Grace" inside "Grace Period"
    t2 = "Grace approved it"
    assert not al.covers(t2, Span(0, 5, "PERSON", 4))      # a lone "Grace" is masked
    assert al.covers("leave balance", Span(0, 13, "PERSON", 4))  # case-insensitive equality
```

- [ ] **Step 2: Run them; expect FAIL (`ImportError` / no `TypeError`).** Run: `uv run --offline pytest -q tests/unit/test_masking_types.py tests/unit/test_masking_engine.py tests/unit/test_masking_allowlist.py`
- [ ] **Step 3: Implement.**
  - **MaskedText:** keep the issuing token private, and make `__replace__`, `__copy__`, `__deepcopy__` and
    `__reduce__` raise `TypeError` (existing tests stay green).
  - **`Allowlist.covers`:** index terms by their casefolded first word, and check whether a term occurrence
    (word-bounded, whitespace-flexible) in the text contains `[span.start, span.end)`.
  - **`allowlist.txt`:** create it with a header comment and the seed terms `PeoplesHR`, `HRM`, `HBS`,
    `Freshdesk`, `ESS`, `SSHR`.
- [ ] **Step 4: Run the tests; expect PASS.** Also run the full unit suite.
- [ ] **Step 5: Commit** `feat(masking): span engine, numbering, allow-list; MaskedText cannot be forged`

### Task 2: Common patterns (layer 2) and the 8-digit catch-all (layer 5)

**Files:**
- Create: `kb_core/masking/patterns/__init__.py`, `email.py`, `phone.py`, `id_code.py`, `employee_no.py`, `money.py`, `dob.py`, `long_number.py`
- Test: `tests/unit/test_masking_patterns.py`

**Interfaces:**
- Consumes: `Span`, `Kind` (Task 1).
- Produces: each module has `KIND: Kind`, `LAYER: int`, `VERIFIED = False` and `def find(text: str) -> list[Span]`.
  - Kinds: email→EMAIL, phone→PHONE, id_code→NATIONAL_ID, employee_no→EMPLOYEE_ID, money→AMOUNT, dob→DOB,
    long_number→NUMBER.
  - Layer: 5 for long_number, 2 for the others.
  - `patterns.COMMON = (email, phone, id_code, employee_no, money, dob)` and `patterns.CATCH_ALL = long_number`.
- **employee_no** (owner, 2026-10-11: mask employee numbers). A number of 3–10 digits right after an employee
  label: `Emp`, `Emp.`, `Emp No`, `Employee`, `Employee No`, `Employee Number(s)`, `Employee ID`, `EPF`, `EPF No`,
  `Staff No`, `Staff ID`. The label is case-insensitive and may be followed by `:`, `#`, `-` or Markdown bold `**`.
  A range after a label (`N to M`, `N - M`, `N–M`) masks both numbers. Only the number is masked; the label
  stays.
- Before matching, every `find` handles NBSP and other Unicode spaces, en/em dashes and `\r\n` the way it
  handles ASCII. Spans index the original text.

- [ ] **Step 1: Write the failing tests.** Parametrise; every value is embedded in a sentence ("Please check
  {v} today.").
  - Positive: the module for that kind returns a span that covers the value. Money and dob spans may include
    the currency or label.
  - Near-miss: no module in `COMMON` or `CATCH_ALL` returns any span.
  - Add `test_crlf_inside_text`: in `"Phone:
+94 77 123 4567
Rs. 85,000"` the phone and the
    amount are both covered.

```python
MUST_MASK = {
  "EMAIL": ["nimal.perera@example.com", "A.B-c+tag@sub.example.co.uk"],
  "PHONE": ["+94 77 123 4567", "+94771234567", "077-123 4567", "077–123 4567", "(+63) 917 123 4567",
            "+880 1712-345678", "0112 345 678", "+673 712 3456", "+62 812-3456-7890", "+960 7771234"],
  "NATIONAL_ID": ["A123456", "123456789V", "987654321x", "EMP00123", "01-234567", "12-3456789-0",
                  "123-456-789-000", "1234-5678-9012", "12.345.678.9-012.345"],
  "AMOUNT": ["LKR 125,000.00", "Rs. 85,000", "Rs 1,500", "Tk 50,000", "B$ 2,500", "₱25,000", "PHP 25,000",
             "Rp 5.000.000", "IDR 5,000,000", "MVR 12,000", "Rf 900", "USD 1,200.50", "$1,200",
             "salary is 125000", "basic of 85,000.00", "allowance 7,500"],
  "DOB": ["DOB: 12/05/1990", "date of birth 1990-05-12", "born on 12 May 1990", "Birthday: May 12, 1990"],
  "NUMBER": ["123456789012", "9876543210123456"],
  "EMPLOYEE_ID": ["Emp 204560", "Emp **204560**", "Employee No: 4521", "EPF 12345", "Emp. No 0042",
                  "employee ID 98765", "Employee numbers 204500 to 204560"],
}
NEAR_MISS = ["version 2.3.1", "V 1.0.4", "section 8.1.2", "page 12 of 40", "2026-10-06", "06/10/2026",
             "on 12 May 2026", "10:30", "14:45:00", "ticket #12345", "ticket 1234567", "HBS-HRM-ABS-UGD",
             "PAY-PHIL", "50 days", "2 hours", "3 employees", "100%", "FY2026", "HTTP 404", "error 500",
             "Windows 11", "Rs", "salary slip", "the basic rules", "3 employees", "50 employees joined",
             "Employee Self Service", "employee 3 of 10"]

def test_every_pattern_is_unverified():
    assert all(m.VERIFIED is False for m in (*patterns.COMMON, patterns.CATCH_ALL))
```
  An ID-like code is a single token with at least one letter and at least five digits (`A123456`, `EMP00123`),
  or a digit group sequence joined by `-` or `.` that totals at least 7 digits and is not a date or version.
  The tests pin the edges.
- [ ] **Step 2: Run; expect FAIL.** `uv run --offline pytest -q tests/unit/test_masking_patterns.py`
- [ ] **Step 3: Implement one small module per pattern.** A value that two patterns both match is fine: the
  engine resolves it. The tests check that the value is covered, not which pattern won, except where a kind
  is listed.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat(masking): common patterns and the 8-digit catch-all (verified=False)`

### Task 3: Known values (layer 1), per-client patterns (layer 3), names (layer 4)

**Files:**
- Create: `kb_core/masking/known.py`, `kb_core/masking/client_patterns.py`, `kb_core/masking/names.py`
- Modify: `kb_core/config.py` (+ `masking_client_patterns_file: Path | None = None`), `.env.example` (`MASKING_CLIENT_PATTERNS_FILE=`)
- Test: `tests/unit/test_masking_known.py`, `tests/unit/test_masking_client_patterns.py`, `tests/unit/test_masking_names.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class KnownValues: people: tuple[str, ...] = (); emails: tuple[str, ...] = (); phones: tuple[str, ...] = (); companies: tuple[str, ...] = ()`
  - `known.find(text: str, known: KnownValues) -> list[Span]`: layer 1, exact, case-insensitive,
    word-bounded and whitespace-flexible. Kinds: people→PERSON, emails→EMAIL, phones→PHONE (also matched
    digits-only against digit runs in the text), companies→COMPANY. Values shorter than 2 characters are
    ignored.
  - `client_patterns.load(path: Path | None) -> dict[int, tuple[re.Pattern[str], ...]]`. The file is JSON
    shaped `{"42": ["EMP\\d{5}"]}`. A bad regex raises `ValueError` naming the company id and the pattern
    index. A missing or `None` path gives `{}`.
  - `client_patterns.find(text: str, patterns: Sequence[re.Pattern[str]]) -> list[Span]`: layer 3,
    EMPLOYEE_ID.
  - `names.find(text: str) -> list[Span]`: layer 4, PERSON. It combines:
    - Presidio `AnalyzerEngine` (spaCy `en_core_web_lg`, entity `PERSON`, score ≥ 0.6), built once per process
      with `functools.cache`;
    - a salutation rule: 1–3 capitalised words directly after `Hi`, `Hello`, `Dear` or `Attn:`, or on the line
      after `Regards,`, `Thanks,`, `Thank you,` or `Best regards,`.

- [ ] **Step 1: Write the failing tests**

```python
def test_known_values_exact_case_insensitive():
    kv = KnownValues(people=("Nimal Perera",), emails=("np@example.com",), phones=("+94771234567",), companies=("Acme Lanka (Pvt) Ltd",))
    text = "NIMAL PERERA of acme lanka (pvt) ltd, NP@example.com, call 0771234567"
    kinds = sorted(s.kind for s in known.find(text, kv))
    assert kinds == ["COMPANY", "EMAIL", "PERSON", "PHONE"]

def test_client_pattern_file_and_bad_regex(tmp_path):
    good = tmp_path / "p.json"; good.write_text('{"42": ["EMP\\\\d{5}"]}')
    pats = client_patterns.load(good)
    assert [s.kind for s in client_patterns.find("id EMP12345 ok", pats[42])] == ["EMPLOYEE_ID"]
    bad = tmp_path / "b.json"; bad.write_text('{"7": ["(unclosed"]}')
    with pytest.raises(ValueError, match=r"company 7.*pattern 0"):
        client_patterns.load(bad)

@pytest.mark.parametrize("text,name", [
    ("Hi Kasun,\nI cannot apply leave.", "Kasun"),
    ("Dear Dilani Fernando,", "Dilani Fernando"),
    ("Thanks,\nRuwan", "Ruwan"),
    ("The request was approved by John Smith yesterday.", "John Smith"),
    ("Maria Santos submitted the claim.", "Maria Santos"),
])
def test_names_found(text, name):
    assert any(text[s.start:s.end] == name for s in names.find(text))

def test_names_ignore_plain_product_text():
    assert names.find("Leave entry screen shows the balance as zero.") == []
```
- [ ] **Step 2: Run; expect FAIL.** `uv run --offline pytest -q tests/unit/test_masking_known.py tests/unit/test_masking_client_patterns.py tests/unit/test_masking_names.py`
- [ ] **Step 3: Implement.** In tests, share the cached analyzer through a session fixture (model load is
  about 5–10 s).
- [ ] **Step 4: Run; expect PASS.** Run the full unit suite as well.
- [ ] **Step 5: Commit** `feat(masking): known Freshdesk values, per-client patterns, names via Presidio`

### Task 4: PiiMasker, MaskSession, unmask, leak check, allow-list from the guides, leak test

**Files:**
- Create: `kb_core/masking/masker.py`, `tests/fixtures/masking/synthetic_tickets.json`
- Modify: `kb_core/masking/__init__.py` (exports), `kb_core/masking/types.py` (`default_masker()` returns the real masker; remove `_UnavailableMasker`, keep the `Masker` protocol), `kb_core/masking/allowlist.py` (+ `guide_terms(conn)`)
- Test: `tests/unit/test_masking_masker.py`, `tests/unit/test_masking_leaks.py`, `tests/integration/test_masking_allowlist_db.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `class PiiMasker(allowlist: Allowlist, client_patterns: Mapping[int, tuple[re.Pattern[str], ...]] = {})`
    - `.mask(text: str) -> MaskedText`: a fresh session with no known values (satisfies `Masker`)
    - `.session(known: KnownValues | None = None, company_id: int | None = None) -> MaskSession`
  - `class MaskSession`
    - `.mask(text: str) -> MaskedText`: runs layers 1–5, drops allow-listed spans of layers 2–5, resolves,
      applies, and keeps the numbering across calls
    - `.mapping -> Mapping[str, str]`: read-only
    - `.unmask(text: str) -> str`: replaces known placeholders and leaves unknown ones as they are
    - `.find_leaks(text: str) -> list[Leak]`
  - `@dataclass(frozen=True) class Leak: kind: Kind; value: str` (`repr` shows the kind only)
  - `def guide_terms(conn) -> list[str]`, built from:
    - `modules.name`;
    - every `heading_path` part of active guide chunks except `PeoplesHR`, with a leading section number
      stripped;
    - `**bold**` runs of ≤ 6 words in active guide chunk content.
  - `def get_masker(conn: Conn | None = None, *, settings: Settings | None = None) -> PiiMasker`: cached per
    process. It builds one masker with file terms + `guide_terms(conn)` when it gets a conn, and one with file
    terms only when it gets none. It loads client patterns from settings.
  - `default_masker() -> Masker` returns `get_masker()`.
- `find_leaks(text)` reports:
  - every mapping original that appears in the text (case-insensitive);
  - every span layers 1, 2 and 5 would mask in the text, outside placeholders.

  Leaks are de-duplicated by (kind, casefolded value). The function is for checking LLM output before
  unmasking.
- `Conn` here is `psycopg.Connection[dict[str, Any]]`, defined locally. Never import `kb_core.search`, which
  imports masking.
- In `tests/unit/test_masking_types.py`, replace `test_default_masker_refuses_until_phase_3` with
  `test_default_masker_masks_email` (`"<EMAIL_1>"` in `default_masker().mask("a@b.com").text`).

- [ ] **Step 1: Write the failing tests**

```python
def test_session_numbering_across_parts_and_unmask(masker):
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    a = s.mask("From Nimal Perera: my email is np@example.com").text
    b = s.mask("Hi Nimal, np@example.com").text
    assert a == "From <PERSON_1>: my email is <EMAIL_1>" and b == "Hi <PERSON_1>, <EMAIL_1>"
    assert s.unmask("Dear <PERSON_1>, we replied to <EMAIL_1>. <PHONE_9>") == "Dear Nimal Perera, we replied to np@example.com. <PHONE_9>"

def test_leaks_found_in_llm_output(masker):
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Nimal Perera cannot log in")
    leaks = s.find_leaks("Hi <PERSON_1>, call +94 77 123 4567 or ask Nimal Perera")
    assert sorted(l.kind for l in leaks) == ["PERSON", "PHONE"] and "Nimal" not in repr(leaks)

def test_mask_never_logs_values(masker, caplog):
    caplog.set_level(logging.DEBUG)
    masker.mask("salary is 125000, email np@example.com")
    assert "125000" not in caplog.text and "np@example.com" not in caplog.text

def test_empty_and_long_input(masker):
    assert masker.mask("   ").text == "   "
    big = ("Hi Kasun, my NIC is 123456789V and phone 0771234567. " * 400)[:20000]
    t0 = time.perf_counter(); out = masker.mask(big).text
    assert time.perf_counter() - t0 < 5 and "123456789V" not in out

def test_synthetic_leak_corpus(masker):
    for t in json.loads(FIXTURE.read_text())["tickets"]:
        s = masker.session(KnownValues(**t["known"]))
        out = " ".join(s.mask(part).text for part in t["parts"])
        for v in t["planted"]:
            assert v.casefold() not in out.casefold(), (t["id"], "planted value survived")
        for v in t["keep"]:
            assert v in out, (t["id"], "allow-listed term was masked")
        assert not re.search(r"\d{8,}", out)
```
- **Fixture.** 12 synthetic tickets, each with:
  - a subject, a body and two replies;
  - a requester and agent given in `known`;
  - other names in salutations, sign-offs and body sentences;
  - every MUST_MASK value of Task 2, spread across the tickets, including employee numbers and an employee-number
    range;
  - salaries in several currencies;
  - a DOB;
  - `keep` terms: module names and screen labels from `allowlist.txt` plus the `masker` fixture's extra terms
    ("Leave Balance", "Grace Period", "Cost Centre").

  The `masker` fixture is `PiiMasker(Allowlist.from_terms(file_terms() + ["Leave Balance", "Grace Period",
  "Cost Centre"]))`.
- **Integration (`test_masking_allowlist_db.py`).** Seed one active guide document with a chunk whose
  `heading_path` is `"PeoplesHR > Absence > 8.1 Leave Entry"` and whose content includes `**Leave Type**`.
  Assert that `guide_terms(db)` contains `Absence`, `Leave Entry` and `Leave Type`, and does not contain
  `PeoplesHR` or `8.1 Leave Entry`. Also assert that an inactive chunk's terms are absent.
- [ ] **Step 2: Run; expect FAIL.** `uv run --offline pytest -q tests/unit/test_masking_masker.py tests/unit/test_masking_leaks.py`
- [ ] **Step 3: Implement.**
  - Never delete or soften a planted value to make the corpus pass.
  - If Presidio misses a planted name that has no salutation, report it as DONE_WITH_CONCERNS with the
    sentence shape (not the name).
- [ ] **Step 4: Run unit + integration; expect PASS.** Run `uv run --offline pytest -q tests/integration/test_masking_allowlist_db.py`
  against the Docker test DB.
- [ ] **Step 5: Commit** `feat(masking): PiiMasker with sessions, local unmask, leak check, guide allow-list`

### Task 5: Wire search and the CLI; docs

**Files:**
- Modify: `kb_core/search.py` (connect first, then `masker or get_masker(db).session(company_id=company_id)`; `clean_fts_text` drops `<KIND_N>` placeholders), `guide_ingestor/cli.py` (remove the Phase-3 refusal branch), `kb_core/masking/__init__.py` (drop `MaskingUnavailableError` once it has no users)
- Modify: `docs/decisions.md` (rows below), `docs/design.md` §6 (one sentence on the in-memory mapping), `docs/build-phases.md` (Phase 3 done; demo order note), `CLAUDE.md` (the search command no longer says "needs Phase 3 masking")
- Test: `tests/unit/test_fts_clean.py` (extend), `tests/unit/test_guide_cli.py` (replace the refusal test), `tests/integration/test_search_masking.py`

**Interfaces:**
- Consumes: `get_masker`, `MaskSession` (Task 4).
- `search()` signature unchanged. With no `masker` given, it uses the guide allow-list from the same connection.

- [ ] **Step 1: Write the failing tests**

```python
def test_fts_text_drops_placeholders():
    assert clean_fts_text("<PERSON_1> cannot see <AMOUNT_2> leave balance").split() == ["cannot", "see", "leave", "balance"]

def test_search_sends_only_masked_text(db, fake_ai, seeded_guides):   # integration
    search("Hi Kasun, np@example.com cannot see leave balance", None, None, conn=db, ai=fake_ai, settings=test_settings)
    sent = fake_ai.embed_masked_inputs[-1].text
    assert "np@example.com" not in sent and "Kasun" not in sent and "<EMAIL_1>" in sent
```
  CLI unit test: `search` with a real masker and FakeAI prints the results and exits 0. The masking-gate
  message no longer exists.
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.** Then add the decisions rows:
  - (a) overlap priority and numbering, including the PERSON part reuse;
  - (b) allow-list sources and the "inside a term occurrence" rule, applied to layers 2–5 only;
  - (c) the in-memory mapping and `unmask` for drafts (owner, 2026-10-11): never stored, logged or sent;
  - (d) the salutation rule and the Presidio score of 0.6;
  - (e) the ID-like code rule, and the employee-number label rule (owner, 2026-10-11);
  - (f) decision 20 is superseded.
- [ ] **Step 4: Run all gates; expect PASS.**
- [ ] **Step 5: Commit** `feat(search): real masking on every query; docs for Phase 3`
