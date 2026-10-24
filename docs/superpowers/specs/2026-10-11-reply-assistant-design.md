# Reply Assistant (management demo): Design

Date: 2026-10-11, amended 2026-10-13 (§0) · Owner: PeoplesHR support lead (the "owner") · Status: built as the demo; amended for the Phase 4 pilot
Builds on: `docs/design.md` (the knowledge-base spec), Phase 2 (guides, pushed at 41619b2), Phase 3 (masking, in progress:
`docs/superpowers/plans/2026-10-11-phase-3-masking.md`).

## 0. Amendment for the Phase 4 pilot (owner, 2026-10-13; decision 77)

The demo described below became **Phase 4 — Pilot with human review** (`docs/build-phases.md`): 2 weeks
or about 300 reviewed tickets. Where this section and the rest of the document disagree, this section wins.

- **Draft format** (replaces the house style of §1 and §4.2 step 5): every draft is

  ```
  Hi,
  [draft reply]
  AI Auto Reply Agent
  ```

  No name in the greeting. The rules on grounding, asking for missing details and not claiming knowledge
  of the client's data stay.
- **Review** (replaces Reject-with-comment and the AI rewrite of §4.3, and the "no editing" non-goal):
  - the draft is shown in an editable box; the reviewer may change it and then approves it;
  - or the reviewer rejects it, gives a reason (required) and writes the correct reply;
  - the approved draft, or the reviewer's own reply, is posted as a Freshdesk **private note** (still
    the only write; it is audited and idempotent). Nothing is sent to customers.
- **Rating** (replaces the three ratings of §4.3 and the first-draft rule of §8): every reviewed draft
  gets one rating, set by the review itself:
  - **Approved as-is**: approved and posted unchanged;
  - **Approved with edits**: the reviewer changed the text before approving;
  - **Rejected** (with the reason): the reviewer wrote the reply.

  The page shows the share of each rating: the pilot's accuracy figure. Masked text only is stored
  (the reviewer's edited text and own replies are masked in the ticket's session before they are stored).
- **Logins** (replaces "no login, only the owner" of §2 and §3, Phase 4b): a login page; one `Admin`
  account whose first password comes from `ADMIN_DEFAULT_PASSWORD` in `.env` and must be changed at first
  login; Admin creates users, locks and unlocks them and resets their passwords on a user management page;
  other users sign in with their corporate e-mail and review tickets. The rules of `docs/design.md`
  §4.7 apply (argon2id, lockout, server-side sessions, CSRF, server-side permission checks). Each
  approval, rejection and post records which user did it.
- **Search eval** (`tests/eval`) and a README for reviewers are part of Phase 4.
- **Past tickets** in drafts come with Phase 5; automatic draft notes with Phase 6a.

## 1. Intent and why

The owner presents this project to management on **Wednesday 14 October 2026** to get budget for the next improvements:
- past-ticket history;
- user accounts for leads and managers;
- country-specific masking;
- quality measurement.

The demo has to show something management can judge with their own eyes. **Real client tickets from last week, each
with a reply drafted automatically from the PeoplesHR user guides**, which the owner approves in one click so that the
draft lands in Freshdesk for the support engineer.

What the drafts must do, in the owner's words:
- review client requests and incidents automatically;
- provide the solution, the guide steps, or an introduction to the topic from the user guides;
- when details are missing, ask the client for them (employee numbers, dates, shift names…) so the engineer can
  investigate;
- be accurate enough that an engineer only needs **small edits**.

Two real replies the owner showed set the style (not copied here; they contain real client data):
- They open with `Hi <full name>,` and have no sign-off; Freshdesk adds the signature.
- The register is formal and short: "Please note that…", "Please be informed that…", "You are advised to…".
- They **explain the system behaviour first**, then **say what the client should do**.
- They often add **a worked example with the key values in bold**, for example: Emp **<number>** · Roster start date:
  <date> · Date of Joining: <date>.

The support team has **no access to client databases**. A draft therefore never claims to know what is in the
client's system. For incidents it suggests the likely causes from the guides, with a check for each.

## 2. Goals, non-goals, anti-goals

**Goals (for 14 Oct)**
1. **Fetch tickets.** For one chosen company, fetch the tickets **created last Monday–Sunday (Asia/Colombo)** with
   status **Open (2) or Pending (3)**.
2. **Draft each ticket** that is waiting on us:
   - mask it;
   - search the guides;
   - draft a reply;
   - leak-check the draft;
   - fill the real names and values back in **locally**.
3. **Review on a local web page** using the inbox layout the owner chose.
   - **Approve:** posts the draft to the ticket as a **Freshdesk private note**.
   - **Reject with a comment:** produces a rewritten draft.
4. **Record for the presentation:** the cost per draft (tokens and USD) and a per-draft rating by a support person.
   These numbers become slides.

**Non-goals (later, or budget items)**
- Past-ticket history in drafts (Phase 4 is on hold). The drafts use the guides only.
- User accounts and logins; multiple reviewers. Only the owner uses it, on their own machine.
- Public replies to clients. Only private notes are posted.
- Reading client screenshots and attachments.
- Editing a draft on the page; you reject with a comment instead.
- Scheduling: drafting runs when the owner clicks, not every morning.
- Tickets where the last public message is ours ("waiting on client"). These are shown, not drafted. The owner will
  decide later whether to draft follow-ups for them.

**Anti-goals (a failure even if it technically works)**
- A draft that **invents** menu paths, settings, screens or steps the guides do not contain.
- A draft that states facts about the client's data (for example "employee X has no roster") as if we had looked.
- **Anything posted to Freshdesk without the owner's click on that ticket.** Anything posted publicly.
- Any personal data reaching OpenAI unmasked, or the mapping (placeholder → real value) being stored, logged or sent.
- Asking the client for details the ticket already gives.

## 3. Constraints (the owner decided these on 2026-10-11)

- **Hard rule 1 changes from "Freshdesk is read-only" to "Freshdesk is read-only, except posting an approved draft as
  a private note."**
  - Exactly one write exists: `POST /api/v2/tickets/{id}/notes` with `private: true`.
  - It lives only in the reply assistant's Freshdesk client.
  - It is called only from the Approve action.
  - The ingestors' clients stay GET-only. `CLAUDE.md` and `docs/design.md` are amended accordingly.
- **Hard rule 2 (mask before OpenAI) holds.**
  - Every piece of ticket text sent to OpenAI goes through a Phase 3 `MaskSession`: subject, description, public
    conversation bodies, and the owner's rejection comments.
- **Names are filled back in locally.**
  - The `MaskSession` holds the mapping in memory only and calls `unmask()` on the draft before showing it.
  - The mapping is never written to disk or the database, never logged, never sent.
- **Only public conversations are used.** Private notes are dropped: they may hold internal remarks that must not
  shape a client reply. Attachments are never downloaded; the page says "N attachments, not read".
- **The page is reachable only on this machine** at `127.0.0.1`, with no login for the demo.
  - The page does post to Freshdesk, so every state-changing request carries a per-server-start CSRF token and is
    refused with a foreign `Origin`. Another website open in the same browser must not be able to trigger an Approve.
- **Runs natively** with `uv run`, like the rest of Delivery 1. It reuses `kb_core.search`, `kb_core.masking`,
  `kb_core.ai` and the settings.
- **Stack** (already in the project): FastAPI + Jinja2 + uvicorn, httpx + tenacity, openai, pydantic-settings, pytest
  with fakes.
  - Tests never call Freshdesk or OpenAI.
  - Fixtures are synthetic; no real ticket data goes in the repo.
- **Draft model: `gpt-4.1`** (owner, 2026-10-11), set in `DRAFT_MODEL` (separate from `LLM_MODEL`). It costs about
  1–2 cents per draft. The owner prefers accuracy over cost.
- **Employee numbers are masked** (owner, 2026-10-11). Phase 3 adds a label-based `employee_no` pattern
  (`Emp 204560`, `Employee No: 4521`, `EPF 12345`, ranges after a label) → `<EMPLOYEE_ID_n>`. The draft shows the
  real numbers after local fill-in.
- **Notes are posted with the owner's own Freshdesk API key** (owner, 2026-10-11), so they show the owner as author.
  The label line (§8) tells engineers the note is an AI draft.
- **Freshdesk rate limit:** respect `FRESHDESK_CALLS_PER_MINUTE` (default 30).

## 4. How it works

### 4.1 Fetch ("Fetch and draft" for company C, week W)

- **Tickets.** Created in W (Mon 00:00 – Sun 24:00 Asia/Colombo, converted to UTC), company C, status 2 or 3. Builder:
  choose the Freshdesk endpoint (search/filter or list + local filter) after checking the Freshdesk v2 API docs;
  paginate fully.
- **Per ticket:**
  - the ticket (use the plain-text fields: `description_text`, not the HTML `description`);
  - all public conversations (`GET /tickets/{id}/conversations`, paginated; use `body_text`, not
    `body`). The masker also turns any HTML it gets into plain text first, but the `*_text` fields
    are the source;
  - the requester contact;
  - the company;
  - the agent list (cached per run);
  - the company's contacts (cached per company).
- **Known values for masking** (`KnownValues`):
  - `people`: the requester's name and the agent names (masked whole, word by word and in runs of
    words);
  - `emails` and `phones`: the requester's;
  - `companies`: the company name;
  - `contacts`: the names of the company's other contacts (masked by their full name only, so
    hundreds of contacts do not turn everyday words such as "May" or "Mark" into people).
- **Waiting on client.** A ticket whose last public message is from an agent is marked "Waiting on client" and not
  drafted.

### 4.2 Draft (per ticket waiting on us)

1. **Mask.** Open one `MaskSession(known, company_id)` for the ticket and mask the subject, description and every
   public conversation (oldest first) in that session, so numbering is consistent.
2. **Search.**
   - Run `kb_core.search()` on the masked ticket text (latest client message weighted first; builder's call how), with
     `company_id=C`.
   - **Module.** The ticket form has a module field, but the client fills it in and it is often wrong (owner,
    2026-10-11). It is therefore **a hint, never a hard filter**: search all guides (`module_code=None`), run a
    second search filtered to the hinted module, and merge both with reciprocal rank fusion. The prompt names the
    field as "client-selected module (may be wrong)". Builder: find the field name and its values through `GET
    /api/v2/ticket_fields`, and keep the value → guide module code mapping in a small config file. An unmapped value
    means no hint.
   - Use the top guide hits only (`k_tickets=0`; no ticket history yet).
3. **LLM call** with `DRAFT_MODEL`. The prompt lives in a file, `reply_assistant/prompts/draft.md`. Inputs:
   - the masked conversation;
   - the guide hits (heading path + content);
   - the house style (§1);
   - the rules below;
   - on a rewrite, the previous draft and the owner's masked comment.
4. **Output: structured JSON.**
   - `kind`: `how_to` | `incident` | `unclear`
   - `confidence`: `high` | `check` | `low`
   - `reply`: Markdown, using placeholders exactly as given
   - `guide_sections_used`: chunk ids, a subset of the hits
   - `asked_client_for`: short phrases
   - `notes_for_engineer`: one or two lines, never posted
5. **Rules given to the model:**
   - Use only facts from the guide hits. If they don't cover it, say so and ask; never invent screens, menus, steps or
     settings.
   - Never claim knowledge of the client's data. For incidents, give the likely causes from the guides as checks.
   - Ask only for missing details: employee number, date or period, shift or roster name, screen, exact error message,
     screenshot. Don't ask for anything the ticket already gives.
   - House style:
     - `Hi <PERSON_n>,`, using the requester's placeholder;
     - explain the behaviour, then the action;
     - a worked example with bold values when it helps;
     - no sign-off.
   - Keep placeholders exactly as given, and never invent new personal data.
6. **Leak check** (decision 67). Run `session.find_leaks(reply)` and `session.stray_placeholders(reply)`.
   - **Block** Approve, with confidence `low` and "draft contains personal data from the ticket; rewrite",
     on any leak with `echo` True (a value this ticket held) or of layer 1 (a known Freshdesk value), and on
     any stray placeholder (`<Person_3>`, `[PERSON_3]`, an invented `<PERSON_9>`): `unmask` would leave it in
     the note.
   - **Warn** on the other leaks (new amounts, numbers, dates or names, usually the worked examples the house
     style asks for): show them to the owner on the review page, highlighted, and let Approve go ahead.
7. **Unmask locally** for display and posting.
8. **Record tokens and cost** (prices from config) on the draft.

**Grounding check** (builder: cheap and mechanical). A `guide_sections_used` id that wasn't among the hits is dropped.
A draft with `kind=how_to` and no sections used is downgraded to `check`.

### 4.3 Review page (inbox layout; the mockup was approved)

- **Top bar:**
  - a company selector (all companies from Freshdesk, searchable);
  - the week (defaulting to last week);
  - **Fetch and draft**;
  - counters: tickets · drafted · approved · rejected · posted · average cost per draft.
- **Left list:** ticket number, subject and status. The status is one of:
  - `Drafting…`
  - `Draft ready (High / Check / Low)`
  - `Waiting on client`
  - `Rewriting…`
  - `Approved → Posted ✓`
  - `Post failed`
  - `Write manually` (after 3 rejections)
- **Right side:**
  - the client conversation (unmasked, as in Freshdesk);
  - the draft (unmasked);
  - a line for the owner only: guide sections used (module › heading), confidence, what was asked of the client,
    attachments not read, cost of this draft;
  - **Approve and post as private note**;
  - **Reject**, with a comment box (required);
  - **Rate**: Usable as is / Small edits / Not usable, which can be set by the support rater before or after posting.
- **Approve:**
  - posts the unmasked draft as HTML, converted from Markdown, to `POST /tickets/{id}/notes` with `private: true`;
  - shows `Posted ✓` with the note id;
  - writes an audit entry.
  - It is idempotent: a second click never posts twice.
- **Reject:** the comment is masked in the same session, a rewrite is drafted (§4.2 step 3), and the earlier versions
  stay viewable. After 3 rejections the status becomes `Write manually`.

### 4.4 State and audit

- **Drafts and statuses** are kept so the page survives a restart between Tuesday evening and the Wednesday demo.
  - Anything written to disk or the database is **masked text only**: ticket id, company id, masked draft versions,
    the owner's masked comments, kind, confidence, token counts, rating, status, note id.
  - After a restart, the page re-fetches each ticket and rebuilds its `MaskSession`, which is deterministic for the
    same input, to unmask for display. If the ticket changed meanwhile, its draft is marked stale.
  - Store a SHA-256 of the masked texts with each draft; after a rebuild, mask again and mark the draft stale
    when the hash differs (the numbering can change when the guides' allow-list, the contacts or the model
    changed).
  - Builder's call: new tables via Alembic migration 0002 in the `kb` database, or a local JSON store under `data/`
    (git-ignored). Choose the simpler one that meets this.
- **Audit:** an append-only record per Freshdesk write:
  - when;
  - ticket id;
  - note id;
  - a hash of the posted body;
  - the draft version;
  - the result (posted / failed + HTTP status).

  It never holds the unmasked body.

### 4.5 Packaging and commands

- **New package:** `reply_assistant/` in this repo, with `__main__.py`, `cli.py`, `freshdesk.py`, `drafting.py`,
  `web.py`, `templates/` and `prompts/draft.md`.
- **Commands:**
  - `uv run python -m reply_assistant serve` opens the page at `http://127.0.0.1:${REPLY_UI_PORT:-8090}`.
  - `uv run python -m reply_assistant draft --company <id> --week 2026-10-05 --dry-run` prints the masked text, the
    hits and the draft with no Freshdesk write. It is for checking before the demo.
- **New settings:** `FRESHDESK_DOMAIN` and `FRESHDESK_API_KEY` (existing), `DRAFT_MODEL`, `REPLY_UI_PORT`, and the
  token prices used for the cost display.

## 5. Testing

- **Unit tests:**
  - window maths (Asia/Colombo week → UTC);
  - waiting-on-client detection;
  - the masking of every text that reaches the AI fake (assert no planted value);
  - the grounding check;
  - the leak block on Approve;
  - idempotent Approve;
  - the CSRF/Origin refusal;
  - the 3-rejection cap.
- **Static test:** the only non-GET Freshdesk call in the repo is the notes POST in `reply_assistant/freshdesk.py`,
  and it always sends `private: true`. `ticket_ingestor/` stays GET-only.
- **Integration:**
  - a fake Freshdesk serving synthetic JSON for a week of tickets (new, waiting on client, private-note-only, with
    attachments);
  - FakeAI returning canned JSON drafts;
  - the real masking;
  - the Phase 2 test DB with seeded guide chunks.

  Drive Fetch → draft → reject → rewrite → approve and assert what would be posted.
- **Before the demo (manual):** a `--dry-run` on one real company, then a few approvals on real tickets.
  - The support rater rates about 20 drafts.
  - The counts feed the presentation pack.

## 6. Left to the builder

- Freshdesk endpoints and pagination details (verify against the v2 docs).
- Prompt wording within the rules above.
- How the latest client message is weighted in the search query.
- The Markdown → HTML conversion.
- Page styling (plain and readable; it will be projected).
- The storage choice in §4.4.
- The exact JSON schema validation and retry when the model returns malformed JSON (one retry, then `low` with a
  note).

## 7. Open questions for the owner

- **Waiting on client:** draft a polite follow-up, or skip? Deferred by the owner; skip for now.
- **Module field:** answered. It exists but is unreliable, so it is used as a hint (§4.2 step 2).

## 8. Calls made by the designer (the owner should check these)

- **Two steps before OpenAI sees anything.** The top bar has **Fetch** (Freshdesk only, no OpenAI) and then
  **Draft all** (masked text goes to OpenAI).
  - After Fetch, every ticket has a **"Show masked text"** toggle, so the owner can check what OpenAI will receive
    before clicking Draft.
  - The CLI has `draft --mask-only` (no OpenAI at all).
  - Why: the Phase 3 patterns are lean and still `VERIFIED = False`.
- **House style comes from synthetic examples.** `prompts/draft.md` holds 2–3 synthetic few-shot replies written in
  the style of §1. No real reply text goes in the repo. On Tuesday the owner tunes the style through Reject comments.
- **Every posted note starts with one label line:** `AI draft, approved for engineer use. Check before sending to the
  client.`
- **`DRAFT_MODEL` and the token prices are required settings with no defaults,** so the cost slide is never based on
  guessed prices.
- **Rating.**
  - The support rater sits at the owner's machine. No rater name is stored.
  - A rating applies to the **first** draft of a ticket, which is what the automation produced alone. The slide shows
    the share of first drafts rated Usable as is / Small edits / Not usable.
- **Demo format.**
  - Tuesday evening: drafts are pre-run for the chosen company.
  - Wednesday: the owner reviews, rejects and approves live, and runs one live Fetch and Draft on a single ticket as
    the "watch it happen" moment.
  - Persistence across a restart (§4.4) therefore stays in scope.
- **Build order, with cut order if time runs short.**
  - First, one vertical slice: fetch → mask → search → draft → view → approve.
  - Then reject/rewrite, persistence, rating, cost display.
  - The CSRF/Origin protection and the two-step OpenAI gate are never cut.
- **Prerequisite on Monday:** the one-time guide load (`guide_ingestor scan`) on the owner's PostgreSQL, which needs
  the owner's OpenAI key.
- **Rejection comments go through the ticket's mask session before they reach OpenAI,** like all ticket text.
