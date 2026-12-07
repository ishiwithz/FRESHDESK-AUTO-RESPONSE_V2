# Design — V2 (WeKnora)

> **Structure confirmed by the project owner on 2026-11-13** (decision 3). Phase 1 builds the part
> marked "Phase 1" below; the rest is decided phase by phase. Record changes in `decisions.md`.

## 1. Goal
Draft a reply for every Open / Pending Freshdesk ticket using WeKnora, and post it as a private
note for a team lead to review in Freshdesk. Learn from reviewed and closed tickets.

## 2. What is ours and what is WeKnora's
| Part | Owner |
| --- | --- |
| Knowledge bases (one per product version), embeddings, retrieval | WeKnora |
| Reply agent and its chat model | WeKnora |
| Freshdesk reading and the private-note write | ours |
| Masking and un-masking of personal data | ours (`kb_core.masking`) |
| Placeholder / leak validation of the reply | ours |
| Audit and ratings (PostgreSQL) | ours |

## 3. Draft service (per Open / Pending ticket)
1. Fetch the ticket and its company (Freshdesk GET). Read the company's **version** field.
2. Map the version ID to a WeKnora KB ID, using a cache refreshed daily or when a KB is missing
   (read-only WeKnora key).
3. Mask personal data on our server (rules from the DB).
4. WeKnora API 1: create a session (title = ticket ID only). API 2: call the reply agent with the KB ID.
5. Validate the reply (placeholders, leaks). Put the real names back on our server.
6. Post as a private note only (Freshdesk POST, `private: true`). Delete the WeKnora session.

### 3.1 Phase 1: the operator page (decisions 4 to 10)
Phase 1 runs the steps above from a small web page instead of a scheduler
(`python -m draft_service serve`, `127.0.0.1` only, no login):

- **Load** every Open / Pending ticket with no human agent reply yet (Freshdesk's automated
  acknowledgement does not count), updated in the last `DRAFT_LOOKBACK_DAYS` days. Replies by the
  agents in `FRESHDESK_AUTOMATION_AGENTS` are automated and do not count either (decision 12).
- **Filter** the list by company; **read** a ticket: title, description, client name, client
  company, ticket ID.
- **Draft** (a click): steps 3 to 5 with one knowledge base, `WEKNORA_KB_ID`, for every ticket
  (step 2, the version → KB mapping, is not built yet). A reply that fails validation is shown as
  not sendable. The WeKnora session is deleted whatever happens.
- **Send** (a click): step 6. The note is `Hi,` / the message / `AI Assistant`, private. The ticket
  is checked again first: if an agent replied or it already has our note, nothing is posted.
- Tickets and drafts are held in memory only; the note ID goes to the log (no database yet).

WeKnora calls: `POST /api/v1/sessions`, `POST /api/v1/agent-chat/{session_id}` (SSE),
`DELETE /api/v1/sessions/{id}`, header `X-API-Key`. The agent call's body is
`{"query": "Subject:<title>.Description:<description>", "agent_id": "…", "knowledge_base_ids": ["…"]}`
(decision 11); the query is the masked ticket.

### 3.2 Phase 2: automatic private notes for selected companies (decision 20)
`serve` also runs a scheduler when `AUTO_DRAFT_COMPANIES` is set. Every
`AUTO_DRAFT_INTERVAL_MINUTES` it reads the Open / Pending tickets of those companies created in the
last `AUTO_DRAFT_WINDOW_HOURS`. A ticket with the automated acknowledgement, no human agent reply
and no AI note is drafted (steps 3 to 5) and, when the draft has no warnings, posted (step 6). Other
drafts are not posted: the page lists them under **Needs attention** to be generated again and sent
by hand. Each ticket is drafted once. The page shows the last and next run and has **Run now**.

## 4. Feedback service (daily)
1. Find closed tickets that have our AI note.
2. Read the team lead's rating note (Approved as is / Approved with Edits / Rejected) and the final
   public reply.
3. Mask personal data. Build the case card from a template (no AI).
4. Save rating and edit size to the audit log. Add the case to the WeKnora KB (API 3).

## 5. Data
PostgreSQL stores audit and ratings: AI note ID, ticket ID, version, rating, edit size, times (UTC).
No ticket text is stored unmasked.

## 6. Configuration (`.env`)
`POSTGRES_PASSWORD`, `DATABASE_URL`, `WEKNORA_BASE_URL`, `WEKNORA_API_KEY`, `FRESHDESK_DOMAIN`,
`FRESHDESK_API_KEY`, `FRESHDESK_CALLS_PER_MINUTE`, `TZ`, `DAILY_SYNC_TIME`, `LOG_LEVEL`,
`MASKING_CLIENT_PATTERNS_FILE`; Phase 1 adds `WEKNORA_KB_ID`, `WEKNORA_AGENT_ID`,
`DRAFT_LOOKBACK_DAYS`, `UI_PORT`, `FRESHDESK_AUTOMATION_AGENTS`. Phase 2 adds
`AUTO_DRAFT_COMPANIES`, `AUTO_DRAFT_INTERVAL_MINUTES`, `AUTO_DRAFT_WINDOW_HOURS`.

## 7. Open questions
- Which WeKnora version and deployment (same VM, Docker)? API 1 and 2 are settled (decision 9);
  which API is "API 3" (add a case)?
- Exact field that holds the company's product version, and the version → KB mapping rules.
- Rating note format the team leads write, and how "edit size" is measured.
- Which models WeKnora uses, and whether text sent to them must stay inside our network.
- How `kb_core.masking`'s allow-list is fed now that V1's guide tables are gone.
