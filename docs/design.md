# Design — V2 (WeKnora)

> **DRAFT.** Written from `docs/architecture-diagram-weknora.svg` so the project owner can correct
> it. Nothing here is final until the owner confirms it; record changes in `decisions.md`.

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
`MASKING_CLIENT_PATTERNS_FILE`.

## 7. Open questions
- Which WeKnora version and deployment (same VM, Docker)? Which of its APIs are the "API 1/2/3"?
- Exact field that holds the company's product version, and the version → KB mapping rules.
- Rating note format the team leads write, and how "edit size" is measured.
- Which models WeKnora uses, and whether text sent to them must stay inside our network.
- How `kb_core.masking`'s allow-list is fed now that V1's guide tables are gone.
