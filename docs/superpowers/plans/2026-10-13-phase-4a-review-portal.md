# Phase 4a — Review Portal (pilot with human review) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the reply demo (`reply_assistant/`) into the Phase 4 pilot portal. Drafts use the fixed
format. The reviewer edits and approves a draft, or rejects it with a reason and writes the reply. Each
review is rated automatically, giving the accuracy figure. A search eval harness and a README complete the
phase. Demo tickets stay and go through exactly the same review flow as live tickets, except that nothing
is posted to Freshdesk.

**Architecture:**
- **Drafting** (`drafting.py`). The model writes only the body. `format_reply()` adds `Hi,` and
  `AI Auto Reply Agent`. The AI rewrite is removed.
- **Review** (`desk.py`).
  - `approve(id, text)` compares the submitted text with the draft. Equal means `approved_as_is`; changed
    means `approved_with_edits`.
  - `reject(id, reason, reply)` means `rejected`.
  - Both post the final text as a private note (live tickets) or only mark the ticket reviewed (demo).
  - Each finished review appends one masked line to `reviews.jsonl`, the source of the accuracy figures.
- **Web** (`web.py`, `templates/index.html`). An editable draft box, a reject form with reason and reply,
  a retry button after a failed post, an accuracy line and `/reviews.csv`. The `/rate` route and the
  rewrite UI go.
- **Eval** (`tests/eval/`). A script, not a pytest test, because it calls the embedding model. It runs
  `kb_core.search` on sample questions and saves recall@5 and first-correct rank per run.

**Tech Stack:** Python 3.12, FastAPI + Jinja2, httpx (MockTransport in tests), pytest, ruff, mypy
strict, uv, PyYAML (dev group, eval only).

**Spec:** `docs/build-phases.md` Phase 4a; `docs/superpowers/specs/2026-10-11-reply-assistant-design.md`
§0 (wins over the rest of that document); `CLAUDE.md` hard rules 1, 2, 7; `docs/decisions.md` 67, 76, 77.

## Global Constraints

- **Draft format, verbatim.** The greeting line is `Hi,` and the last line is `AI Auto Reply Agent`,
  separated from the body by one blank line each:
  `"Hi,\n\n" + body + "\n\nAI Auto Reply Agent"`. No name in the greeting.
- **Ratings, verbatim keys and labels.** `approved_as_is` "Approved as-is", `approved_with_edits`
  "Approved with edits", `rejected` "Rejected". A rejection needs a non-empty reason and a non-empty reply.
- **The only Freshdesk write** is `FreshdeskClient.add_private_note` (`private: true`).
  - It is called only from a live ticket's approve, reject or retry.
  - Demo tickets never call Freshdesk.
  - A second approve or reject never posts twice.
- **Masked text only on disk** (`state.json`, `audit.jsonl`, `reviews.jsonl`, eval runs).
  - The reviewer's final text and reason are masked in the ticket's `MaskSession` before they are stored.
  - Unmasked text lives only in memory.
  - Eval runs store question numbers, never question text.
- **No posted text may hold a placeholder.** Refuse text where `engine.PLACEHOLDER_RE` or
  `session.stray_placeholders()` finds anything.
- **Demo tickets** (negative ids) keep the existing form, are never stored in `state.json`, and are
  reviewed and rated like live tickets. Their reviews are logged with `"demo": true` and counted
  separately from the live pilot figures.
- **Tests:** synthetic data only. Never call OpenAI or Freshdesk; use `FakeAI` and `httpx.MockTransport`.
- **Gates:** `uv run --offline ruff check . && uv run --offline ruff format --check . && uv run --offline
  mypy kb_core guide_ingestor ticket_ingestor admin_ui reply_assistant`, then `uv run --offline pytest -q`.

## Review Focus

1. A browser textarea sends `\r\n` and may add or drop trailing spaces or newlines. An unchanged draft must
   still rate `approved_as_is`. Pinned in Task 2, `test_unchanged_draft_with_crlf_is_approved_as_is`.
2. Double clicks, two tabs, or approve-then-reject on the same ticket must give exactly one post and one
   review line. Pinned in Task 2, `test_second_review_never_posts_again`.
3. A draft blocked by the leak gate, or one still holding a placeholder after unmasking, approved without
   change must be refused. Editing it or rejecting it must work. Pinned in Task 2,
   `test_blocked_draft_must_be_edited_or_rejected`.
4. A `state.json` written by the demo version (no `"version": 2`) must not crash the page. It is moved to
   `state.v1.json` and the portal starts empty. Pinned in Task 2, `test_old_state_file_is_set_aside`.
5. A failed post must keep the review and allow a retry. The retry must write the rating once, with the
   same text. Pinned in Task 2, `test_failed_post_keeps_review_and_retry_posts_once`.

---

### Task 1: Fixed draft format, body-only prompt, no AI rewrite

**Files:**
- Create: `tests/support/reply_world.py`. Move `COMPANY`, `OTHER`, `REQUESTER`, `AGENT`, `CHUNK`,
  `ticket()`, `TICKETS`, `CONVERSATIONS`, `FakeFreshdesk`, `hit()`, `answer()`, `World` and the
  `settings` fixture body (as `make_settings(tmp: Path) -> Settings`) out of
  `tests/unit/test_reply_assistant.py`, unchanged except as stated below.
- Modify: `reply_assistant/drafting.py`, `reply_assistant/prompts/draft.md`,
  `tests/unit/test_reply_assistant.py`.
- Create: `tests/unit/test_reply_format.py`.

**Interfaces:**
- Produces in `reply_assistant/drafting.py`:
  - `REPLY_GREETING = "Hi,"`
  - `REPLY_SIGNATURE = "AI Auto Reply Agent"`
  - `format_reply(body: str) -> str`
  - `draft(prepared, ai, searcher, settings, *, version: int = 1) -> Draft`: the `previous` and
    `comment` parameters are removed.
  - `Draft` loses its `comment` field.
- Produces in `tests/support/reply_world.py`:
  - `World(settings, masker, reply=GOOD)` with `.desk`, `.fd`, `.ai`, `.replies`, `.queries`.
  - `GOOD = "Please note that the balance comes from **Leave Entitlement**."` (a body, not a full reply).
  - Each reply test file keeps a one-line fixture
    `@pytest.fixture def settings(tmp_path): return make_settings(tmp_path)`, and uses the `masker`
    fixture of `tests/unit/conftest.py`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_reply_format.py`:

```python
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Please note X.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("Hi <PERSON_1>,\n\nPlease note X.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("Hello team,\nPlease note X.\n\nBest regards,\nAI Auto Reply Agent",
         "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("Please note X.\n\nThank you.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("  \n Please note X. \n", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
    ],
)
def test_format_reply_wraps_the_body(body: str, expected: str) -> None:
    assert format_reply(body) == expected

def test_a_draft_uses_the_fixed_format(settings, masker) -> None:
    # World default reply GOOD; draft ticket 1
    assert latest.masked_reply == f"Hi,\n\n{GOOD}\n\nAI Auto Reply Agent"

def test_the_prompt_asks_for_the_body_only() -> None:
    text = PROMPT_FILE.read_text(encoding="utf-8")
    assert "Hi <PERSON" not in text and "previous draft" not in text.lower()
    assert "no greeting" in text.lower() and "no sign-off" in text.lower()
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run --offline pytest -q tests/unit/test_reply_format.py`
Expected: FAIL (`format_reply` is not defined).

- [ ] **Step 3: Implement**
  - `format_reply`:
    - strip the text;
    - drop a first line that starts with `hi`, `hello`, `dear` or `good morning/afternoon/evening`
      (ignoring case);
    - repeatedly drop a last non-empty line that is, ignoring case and a trailing `,` `.` `!`, one of:
      `ai auto reply agent`, `regards`, `best regards`, `kind regards`, `warm regards`, `thanks`,
      `thank you`, `sincerely`;
    - strip again and wrap.
  - Call `format_reply` in `draft()` on `out.reply` before `check()`, so the leak gate sees the final
    text. A draft whose model answer was malformed twice keeps `masked_reply=""`.
  - Remove the rewrite path (`previous`, `comment`, "Your previous draft").
  - Prompt `draft.md`:
    - remove "On a rewrite …";
    - replace the house-style greeting and sign-off bullets with: "Write only the body of the reply: no
      greeting and no sign-off. The system adds "Hi," above it and the signature below it."
    - in the two synthetic examples, drop their `Hi <PERSON_n>,` lines.
  - Move the shared fakes into `tests/support/reply_world.py`. Update the existing tests that asserted
    `Hi <PERSON_1>` or `Hi Tharindu Abeywickrama,`: the posted note now starts with `<p>Hi,</p>`.
  - Delete `test_three_rejections_mean_write_manually` and the reject part of
    `test_flow_masks_drafts_rejects_and_posts_once`; Task 2 replaces them.
  - Update `test_a_draft_echoing_ticket_data_is_blocked` so the echo sits in the body, for example
    `"Please call Tharindu Abeywickrama."`.

- [ ] **Step 4: Run the reply tests**

Run: `uv run --offline pytest -q tests/unit/test_reply_format.py tests/unit/test_reply_assistant.py`
Expected: PASS. Tests that still call `desk.reject(id, comment)` or `desk.rate` may be marked
`@pytest.mark.skip(reason="Task 2")` until Task 2 replaces them.

- [ ] **Step 5: Commit** `feat(reply): fixed draft format Hi, / body / AI Auto Reply Agent; drop AI rewrite`

---

### Task 2: Review flow, ratings, reviews log, state v2

**Files:**
- Modify: `reply_assistant/desk.py`.
- Create: `tests/unit/test_reply_review.py`.
- Modify: `tests/unit/test_reply_assistant.py` (remove the Task 1 skips and the tests replaced here).

**Interfaces:**
- Consumes: `format_reply`, `REPLY_SIGNATURE` and `Draft` without `comment` (Task 1);
  `kb_core.masking.engine.PLACEHOLDER_RE`.
- Produces in `reply_assistant/desk.py`:
  - `RATINGS = ("approved_as_is", "approved_with_edits", "rejected")`
  - `STATE_VERSION = 2`
  - `type State` adds `"reviewed_demo"` and drops `"rewriting"`, `"write_manually"`, `"approved_demo"`.
  - `TicketState`:
    - loses `rejections`;
    - `rating: str | None` holds a `RATINGS` key;
    - adds `final_masked: str | None = None`, `reason_masked: str | None = None` and
      `reviewed_at: str | None = None`;
    - adds the memory-only `pending_text: str | None = None`, excluded from `stored()` like `prepared`.
  - `Desk.approve(ticket_id: int, text: str) -> int | None`: the note id, or `None` for a demo ticket.
  - `Desk.reject(ticket_id: int, reason: str, reply: str) -> int | None`
  - `Desk.retry_post(ticket_id: int) -> int | None`
  - `Desk.review_entries() -> list[dict[str, Any]]`: the lines of `reviews.jsonl`.
  - `Desk.accuracy() -> dict[str, dict[str, Any]]`: keys `"live"` and `"demo"`, each
    `{"reviewed": int, "approved_as_is": int, "approved_with_edits": int, "rejected": int,
    "shares": {rating: float}}` (shares in 0..1; `{}` when nothing is reviewed).
  - `normalise_text(text: str) -> str`: CRLF becomes LF, trailing spaces are dropped from each line,
    and the whole text is stripped.
  - `Desk.rate` and `MAX_REJECTIONS` are removed.
  - `draft_one` is allowed in states `fetched`, `failed`, `stale` and `ready` (Draft again), and refused
    after a review.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_reply_review.py`, using `World` from
  `tests/support/reply_world.py`:

```python
def test_unchanged_draft_with_crlf_is_approved_as_is(...):
    # fetch, draft ticket 1; shown = session.unmask(latest.masked_reply)
    note_id = desk.approve(1, shown.replace("\n", "\r\n") + "  \r\n")
    assert desk.tickets[1].rating == "approved_as_is" and fd.notes[0]["private"] is True
    assert fd.notes[0]["body"].startswith("<p>Hi,</p>") and "AI Auto Reply Agent" in fd.notes[0]["body"]
    assert [e["rating"] for e in desk.review_entries()] == ["approved_as_is"]

def test_edited_draft_is_approved_with_edits_and_posts_the_edit(...):
    desk.approve(1, shown.replace("Leave Entitlement", "Leave Entitlement screen"))
    assert desk.tickets[1].rating == "approved_with_edits" and "Leave Entitlement screen" in fd.notes[0]["body"]

def test_reject_posts_the_reviewers_reply_with_the_reason_masked(...):
    desk.reject(1, "Wrong module for Tharindu Abeywickrama", "Hi,\n\nPlease use Payroll > Payslip.")
    t = desk.tickets[1]
    assert t.rating == "rejected" and "Payroll &gt; Payslip" in fd.notes[0]["body"]
    stored = state.json + reviews.jsonl + audit.jsonl
    assert "Tharindu" not in stored and "<PERSON_1>" in t.reason_masked

@pytest.mark.parametrize(("reason", "reply"), [("", "Hi,\n\nx"), ("bad", ""), ("  ", "  ")])
def test_reject_needs_reason_and_reply(..., reason, reply):
    with pytest.raises(DeskError): desk.reject(1, reason, reply)
    assert fd.notes == []

def test_second_review_never_posts_again(...):
    first = desk.approve(1, shown)
    assert desk.approve(1, shown) == first
    with pytest.raises(DeskError): desk.reject(1, "late", "Hi,\n\nx")
    assert len(fd.notes) == 1 and len(desk.review_entries()) == 1

def test_blocked_draft_must_be_edited_or_rejected(...):
    # reply "Please call Tharindu Abeywickrama." -> blocked
    with pytest.raises(DeskError): desk.approve(1, shown)  # unchanged
    desk.approve(1, "Hi,\n\nPlease check Leave Entitlement.\n\nAI Auto Reply Agent")
    assert desk.tickets[1].rating == "approved_with_edits"

def test_text_with_a_placeholder_is_refused(...):
    with pytest.raises(DeskError): desk.approve(1, "Hi <PERSON_1>,\n\nx")
    with pytest.raises(DeskError): desk.reject(1, "r", "Hi [PERSON_2],\n\nx")

def test_failed_post_keeps_review_and_retry_posts_once(...):
    fd.fail_notes = True
    with pytest.raises(DeskError): desk.approve(1, edited)
    assert desk.tickets[1].state == "post_failed" and desk.review_entries() == []
    fd.fail_notes = False
    desk.retry_post(1)
    assert fd.notes[0]["body"] contains the edit and desk.tickets[1].rating == "approved_with_edits"
    assert len(desk.review_entries()) == 1
    assert [a["result"] for a in desk.audit_entries()] == ["failed", "posted"]

def test_demo_ticket_is_reviewed_like_a_live_one_but_never_posted(...):
    tid = desk.add_demo("Leave", "My leave balance is wrong.", "Nadeesha Kumarage")
    desk.approve(tid, edited_text)
    assert desk.tickets[tid].state == "reviewed_demo" and desk.tickets[tid].rating == "approved_with_edits"
    assert fd.requests == [] and desk.review_entries()[0]["demo"] is True
    tid2 = desk.add_demo("Payslip", "Payslip is blank.")
    desk.reject(tid2, "not covered", "Hi,\n\nWe will check.")
    acc = desk.accuracy()
    assert acc["demo"]["reviewed"] == 2 and acc["live"]["reviewed"] == 0

def test_accuracy_shares_count_live_reviews(...):
    # two live tickets: one as-is, one rejected
    assert desk.accuracy()["live"]["shares"] == {"approved_as_is": 0.5, "approved_with_edits": 0.0, "rejected": 0.5}

def test_old_state_file_is_set_aside(settings, masker):
    (settings.reply_data_dir).mkdir(parents=True)
    (settings.reply_data_dir / "state.json").write_text('{"tickets": [{"id": 1, "rejections": 2}]}')
    desk = World(settings, masker).desk
    assert desk.tickets == {} and (settings.reply_data_dir / "state.v1.json").is_file()

def test_reviews_survive_a_restart(...):
    # approve live ticket 1, build a new World on the same settings
    assert again.desk.accuracy()["live"]["reviewed"] == 1 and again.desk.tickets[1].rating == "approved_as_is"
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run --offline pytest -q tests/unit/test_reply_review.py`
Expected: FAIL (wrong `approve` signature, no `review_entries`).

- [ ] **Step 3: Implement in `desk.py`**
  - **One private `_finish(ticket, text, rating, reason)`** used by `approve` and `reject`. Under the lock:
    - a ticket already reviewed (`posted`, `reviewed_demo`) returns its `note_id` (approve) or raises
      `DeskError("Already reviewed")` (reject);
    - otherwise the state must be `ready` and `ticket.prepared` must exist;
    - check the placeholders;
    - set `rating`, `final_masked = session.mask(text).text`,
      `reason_masked = session.mask(reason).text` (reject only), `reviewed_at` and `pending_text`;
    - a demo ticket goes to state `reviewed_demo`; a live ticket goes to state `posting` and then posts
      outside the lock.
  - **After the post** (or for a demo ticket, right away): `_log_review(ticket)` appends
    `{"at", "ticket_id", "demo", "rating", "draft_version", "kind", "confidence", "reason_masked",
    "note_id", "cost_usd"}` to `reviews.jsonl`, and `pending_text` is cleared.
  - **On a post failure:** state `post_failed`; the audit line records `failed`; no review line.
  - **`approve`:**
    - the draft text = `session.unmask(latest.masked_reply)`;
    - `approved_as_is` when `normalise_text(text) == normalise_text(draft)`, otherwise
      `approved_with_edits`;
    - refused when the draft is blocked and the text is unchanged
      (`f"Edit the draft or reject it: {blocked}"`);
    - refused when the text is empty.
  - **`retry_post`:**
    - only in `post_failed` with `pending_text` set;
    - after a restart `pending_text` is gone, so the ticket is reset to `ready` and the reviewer reviews
      it again.
  - **The note body** is `to_html(text)`, the final text only. The old `NOTE_LABEL` line is removed,
    because the signature `AI Auto Reply Agent` marks AI drafts.
  - **Audit lines** also carry `rating`.
  - **`_save`** writes `{"version": STATE_VERSION, ...}`. **`_load`** renames a file without
    `version == 2` to `state.v1.json` (overwriting an older one) and logs a warning.
  - **`TicketState.load`** maps a stored `posting` to `post_failed` with `pending_text=None`;
    `retry_post` then resets it to `ready`.
  - **`counters()`** drops `rejected`/`approved_demo`/`ratings` and adds `reviewed` (live) and
    `reviewed_demo`.

- [ ] **Step 4: Run the reply tests**

Run: `uv run --offline pytest -q tests/unit/test_reply_review.py tests/unit/test_reply_assistant.py tests/unit/test_reply_format.py`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(reply): review flow — edit and approve, reject with reason and reply, ratings, reviews log`

---

### Task 3: Portal page — edit box, reject form, retry, accuracy, CSV

**Files:**
- Modify: `reply_assistant/web.py` and `reply_assistant/templates/index.html`.
- Test: `tests/unit/test_reply_web.py` (create). Move `test_post_requests_need_the_token_and_our_origin`
  and `test_the_demo_form_posts_with_attachments` there from `test_reply_assistant.py`.

**Interfaces:**
- Consumes: `Desk.approve/reject/retry_post/accuracy/review_entries`, `RATINGS` (Task 2);
  `REPLY_SIGNATURE` (Task 1).
- Produces these routes, each `POST` guarded by the existing CSRF and Origin dependency:
  - `POST /tickets/{id}/approve` (form `text`)
  - `POST /tickets/{id}/reject` (form `reason`, `reply`)
  - `POST /tickets/{id}/retry`
  - `GET /reviews.csv`
- `POST /tickets/{id}/rate` is removed. `RATING_LABELS = {"approved_as_is": "Approved as-is",
  "approved_with_edits": "Approved with edits", "rejected": "Rejected"}`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_reply_web.py`, using `TestClient`, the token
  scraped from the page, and Origin `http://127.0.0.1:8090`:

```python
def test_ready_ticket_shows_the_draft_in_an_edit_box(...):
    page = client.get("/?ticket=1").text
    assert '<textarea name="text"' in page and "Hi,\n\nPlease note" in html.unescape(page)
    assert 'action="/tickets/1/reject"' in page and 'name="reason"' in page and 'name="reply"' in page
    assert "/rate" not in page and "rewrite" not in page.lower()

def test_approve_form_posts_the_edited_text(...):
    r = client.post("/tickets/1/approve", data={"csrf": tok, "text": edited}, headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and world.fd.notes and world.desk.tickets[1].rating == "approved_with_edits"
    assert "Approved with edits" in client.get("/?ticket=1").text

def test_reject_without_reason_shows_an_error_and_posts_nothing(...):
    client.post("/tickets/1/reject", data={"csrf": tok, "reason": "", "reply": "Hi,\n\nx"}, headers=ORIGIN)
    assert world.fd.notes == [] and "reason" in client.get("/?ticket=1").text.lower()

def test_review_posts_need_the_token(...):
    assert client.post("/tickets/1/approve", data={"text": "x"}).status_code == 403
    assert client.post("/tickets/1/retry", data={}).status_code == 403

def test_accuracy_line_and_csv(...):
    # approve ticket 1 as-is, reject ticket 2
    page = client.get("/").text
    assert "2 reviewed" in page and "50%" in page
    csv_text = client.get("/reviews.csv").text
    assert csv_text.splitlines()[0] == "at,ticket_id,demo,rating,draft_version,kind,confidence,reason_masked,note_id,cost_usd"
    assert "Tharindu" not in csv_text

def test_demo_ticket_review_on_the_page(...):
    # POST /demo, then approve with text -> page shows "Reviewed (demo, not posted)" and no Freshdesk request
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run --offline pytest -q tests/unit/test_reply_web.py`
Expected: FAIL.

- [ ] **Step 3: Implement**
  - **Ticket in state `ready`:**
    - show `<textarea name="text">` holding the unmasked draft, plus the Approve button. Its label is
      "Approve and post as private note" (live) or "Approve (demo, not posted)" (demo);
    - below it, a reject form: `reason` (required, "Why is the draft wrong?") and `reply` (required,
      pre-filled `Hi,\n\n`) with the button "Reject and post my reply" (live) or "Reject (demo, not
      posted)";
    - a blocked draft shows the reason above the edit box;
    - a "Draft again" button for `ready`, `failed` and `stale`.
  - **Reviewed ticket:** show the rating pill, the reason (unmasked through the session when it is loaded,
    masked otherwise) and the final text (`final_masked` unmasked, or masked after a restart).
  - **Ticket in `post_failed`:** show a "Retry posting" form when `pending_text` is set; otherwise show
    "Review again" (the state is reset to `ready` by `retry_post`).
  - **Remove:** the rate form, the rewrite counter, the "Earlier versions" comment lines and the
    `write_manually` / `rewriting` labels.
  - **`STATE_LABELS`** adds `"reviewed_demo": "Reviewed (demo, not posted)"`; `"posted"` becomes
    "Reviewed → Posted ✓".
  - **Header accuracy line:**
    `Pilot: {n} reviewed · as-is {p}% · with edits {p}% · rejected {p}%`, with `Demo: {m} reviewed` and a
    link to `/reviews.csv`. Percentages are rounded to whole numbers; show "–" when nothing is reviewed.
  - **`/reviews.csv`:** `text/csv`, via the `csv` module, with the column order of the test header.
  - **Keep the demo form** exactly as it is.

- [ ] **Step 4: Run all reply tests**

Run: `uv run --offline pytest -q tests/unit -k reply`
Expected: PASS.

- [ ] **Step 5: Check by hand.** Run a scratch server with `World` (fake Freshdesk and AI) and take
  screenshots:
  1. edit and approve;
  2. reject with a reason and a reply;
  3. retry after a failed post;
  4. a demo ticket through both paths.

- [ ] **Step 6: Commit** `feat(reply): review page — edit box, reject with reply, retry, pilot accuracy, reviews.csv`

---

### Task 4: Search eval harness

**Files:**
- Create: `tests/eval/__init__.py`, `tests/eval/harness.py`, `tests/eval/run.py`,
  `tests/eval/questions.example.yaml`, `tests/unit/test_eval_harness.py`.
- Modify: `.gitignore` (add `data/eval/`).

**Interfaces:**
- Produces in `tests/eval/harness.py`:
  - `@dataclass(frozen=True) class EvalCase: question: str; expected: tuple[str, ...]; company_id: int | None = None`
  - `@dataclass(frozen=True) class CaseResult: number: int; rank: int | None; labels: tuple[str, ...]`
  - `load_cases(path: Path) -> list[EvalCase]`: a YAML list of `{question, expected: str | list[str],
    company_id?}`. It raises `ValueError` naming the 1-based case number when `question` or `expected`
    is missing or empty.
  - `first_correct_rank(labels: Sequence[str], expected: Sequence[str]) -> int | None`: 1-based. A label
    matches when one of the expected strings, casefolded, is contained in the casefolded label.
  - `run_eval(cases: Sequence[EvalCase], search: Callable[[str, int | None], list[str]], k: int = 5) -> list[CaseResult]`
  - `summarise(results: Sequence[CaseResult], k: int = 5) -> dict[str, Any]`: `{"cases", "found",
    "recall_at_k", "mean_first_correct_rank", "mrr", "k"}`. Rank mean over found cases only; `None`
    when none are found.
  - `save_run(results, summary, out_dir: Path, meta: dict[str, Any]) -> Path`: writes
    `out_dir / f"{UTC %Y%m%dT%H%M%SZ}.json"` holding `meta`, `summary` and per-case
    `{number, rank, labels}`. No question text.
- `tests/eval/run.py`: `python -m tests.eval.run [--questions data/eval/questions.yaml] [--k 5]
  [--out data/eval/runs]`.
  - It wraps `kb_core.search.search(question, company_id, None, k_guides=k, k_tickets=0)` and returns
    `reply_assistant.drafting.section_label(hit)` per hit.
  - It prints one line per case (`#3 rank 2` or `#3 not in top 5`) and the summary.
  - Exit code 2 when the questions file is missing, with a message pointing to
    `tests/eval/questions.example.yaml`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_eval_harness.py`:

```python
def test_first_correct_rank_matches_case_insensitive_substrings():
    labels = ["Payroll > Payslip", "Absence > Leave > Leave Entitlement"]
    assert first_correct_rank(labels, ["leave entitlement"]) == 2
    assert first_correct_rank(labels, ["Roster"]) is None

def test_summary_counts_recall_and_ranks():
    results = [CaseResult(1, 1, ()), CaseResult(2, 3, ()), CaseResult(3, None, ())]
    s = summarise(results, k=5)
    assert s["recall_at_k"] == pytest.approx(2 / 3) and s["mean_first_correct_rank"] == 2.0
    assert s["mrr"] == pytest.approx((1 + 1 / 3 + 0) / 3)

def test_run_eval_uses_the_search_and_cuts_at_k():
    cases = [EvalCase("q1", ("b",)), EvalCase("q2", ("z",), company_id=7)]
    calls = []
    def search(q, c): calls.append((q, c)); return ["a", "b", "c", "d", "e", "f"]
    assert [r.rank for r in run_eval(cases, search, k=5)] == [2, None] and calls[1] == ("q2", 7)

def test_load_cases_reads_yaml_and_names_a_bad_case(tmp_path):
    good: two cases, one with expected as a list -> tuple
    bad: second case without expected -> ValueError mentioning "case 2"

def test_saved_run_holds_no_question_text(tmp_path):
    path = save_run(run_eval([EvalCase("secret question", ("b",))], lambda q, c: ["b"]), {...}, tmp_path, {"model": "m"})
    assert "secret question" not in path.read_text() and json.loads(path.read_text())["cases"][0]["rank"] == 1

def test_example_questions_file_loads():
    assert len(load_cases(Path("tests/eval/questions.example.yaml"))) >= 3
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run --offline pytest -q tests/unit/test_eval_harness.py`
Expected: FAIL (no module `tests.eval.harness`).

- [ ] **Step 3: Implement** the harness and `run.py`.
  - In `questions.example.yaml`, put 3 synthetic questions whose `expected` strings are real section
    labels. Get them from `uv run python -m guide_ingestor search "<question>"` on the local guide DB,
    and copy only the label text.
  - Add a comment block explaining the format, and that real questions go in the git-ignored
    `data/eval/questions.yaml` and must not hold client names.

- [ ] **Step 4: Run tests, then the script once on the real guides** (one embedding call per question)

Run: `uv run --offline pytest -q tests/unit/test_eval_harness.py`, then
`uv run python -m tests.eval.run --questions tests/eval/questions.example.yaml`
Expected: tests PASS; the script prints 3 case lines and a summary, and writes `data/eval/runs/<ts>.json`.
If the AI key or DB is unavailable, report that and skip the live run.

- [ ] **Step 5: Commit** `feat(eval): search eval harness — recall@k, first-correct rank, saved runs`

---

### Task 5: README, docs and phase gates

**Files:**
- Modify: `README.md` (currently only a title), `CLAUDE.md` (commands), `docs/decisions.md` (decision 78),
  `.env.example` (comment on `DRAFT_MODEL` only if needed).

- [ ] **Step 1: Write `README.md`**, with these sections in this order:
  1. What it is (two sentences).
  2. Setup (`uv sync`, PostgreSQL via `scripts/README.md`, `.env` from `.env.example`, naming
     `DATABASE_URL`, `OPENAI_*`, `EMBEDDING_MODEL`, `DRAFT_MODEL`, the draft prices, `FRESHDESK_DOMAIN`,
     `FRESHDESK_API_KEY` and `REPLY_COMPANIES`).
  3. Load the guides (`guide_ingestor scan`; add a guide by copying the PDF into `data/user-guides/`).
  4. Run the review portal (`reply_assistant serve`, http://127.0.0.1:8090).
  5. **For pilot reviewers:**
     - Fetch, then Draft all;
     - read the client conversation;
     - edit the draft box and Approve, or Reject with a reason and your own reply;
     - what each rating means;
     - demo tickets;
     - the accuracy line and `reviews.csv`.
  6. Search eval (`python -m tests.eval.run`).
  7. Tests and checks (the gate commands).
  8. Rules in short (link `CLAUDE.md`).
- [ ] **Step 2: Update `CLAUDE.md`.** Replace `uv run pytest tests/eval` in Commands with
  `uv run python -m tests.eval.run` (search eval; calls the embedding model, so it is not part of pytest).
- [ ] **Step 3: Add decision 78 to `docs/decisions.md`** covering these Phase 4a build choices:
  - the model writes the body only and `format_reply` adds `Hi,` and `AI Auto Reply Agent`;
  - the old note label line is dropped (the signature marks AI drafts);
  - the reviewer's own reply is posted as typed;
  - the rating is set by the review action (as-is when the normalised text is unchanged);
  - a blocked draft must be edited or rejected;
  - `reviews.jsonl` is the accuracy source (masked, demo lines flagged), plus `/reviews.csv`;
  - `state.json` is version 2 and an older file is set aside;
  - the search eval is a script under `tests/eval`, its runs are saved without question text, and real
    questions go in git-ignored `data/eval/`;
  - the reviewer's identity is added in Phase 4b.
- [ ] **Step 4: Run every gate and show the output**

Run: `uv run --offline ruff check . && uv run --offline ruff format --check . && uv run --offline mypy kb_core guide_ingestor ticket_ingestor admin_ui reply_assistant && uv run --offline pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit** `docs: README for the pilot portal; decision 78; eval command`
