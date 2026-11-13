# Decisions

Choices made where `docs/design.md` is silent or ambiguous, each confirmed with the project owner.
Newest at the bottom. If a decision changes the spec itself, the spec is amended too.

| # | Date | Topic | Decision | Why |
| --- | --- | --- | --- | --- |
| 1 | 2026-10-24 | V2 as a new repo | V2 is a separate repo seeded from V1 (history kept, V1 tagged `v1-final`), not an `.env` switch inside V1. | The flows differ (WeKnora does retrieval and drafting in one call; no portal or logins), so a toggle would double the code paths and rules. |
| 2 | 2026-10-24 | What V2 keeps from V1 | `kb_core.masking`, config, logging, scheduler helpers and the Freshdesk client. | These are independent of the V1 knowledge base. |
| 3 | 2026-11-13 | Design confirmed; Phase 1 scope | `design.md` is confirmed as the structure. Phase 1 = load Open / Pending tickets, draft with WeKnora, send the private note. Other phases are decided later. | Owner's instruction. |
| 4 | 2026-11-13 | Which tickets Phase 1 loads | Open / Pending tickets with **no human agent reply yet**; Freshdesk's automated acknowledgement does not count as a reply. | The AI note is the first-response draft. |
| 5 | 2026-11-13 | Operator page | Phase 1 is driven from a small web page served by the draft service: every loaded ticket, a company filter, ticket details (title, description, client name, client company, ticket ID), a Draft button and a Send button. It listens on `127.0.0.1` only and has no login. | The owner wants to filter and read tickets on screen; local-only keeps unmasked ticket details off the network without adding a login. |
| 6 | 2026-11-13 | Draft and send are clicks | Nothing is drafted or posted without a click per ticket. The draft is shown, not editable; Send posts the draft held on the server. | The owner reviews before a note is written to Freshdesk. |
| 7 | 2026-11-13 | One knowledge base in Phase 1 | Every ticket uses `WEKNORA_KB_ID`; the company version → KB mapping (design §3 step 2) comes in a later phase. | The version field and mapping rules are still open. |
| 8 | 2026-11-13 | Private note format | `Hi,` / the message / `AI Assistant`. No client name in the greeting. The `AI Assistant` sign-off also marks the note as ours. | Owner's format. |
| 9 | 2026-11-13 | WeKnora APIs | API 1 = `POST /api/v1/sessions`; API 2 = `POST /api/v1/agent-chat/{session_id}` (SSE); cleanup = `DELETE /api/v1/sessions/{id}`; header `X-API-Key`. | From WeKnora's public `docs/swagger.yaml`. |
| 10 | 2026-11-13 | No database in Phase 1 | Tickets and drafts are held in memory only; the note ID goes to the structured log. Audit in PostgreSQL comes in a later phase. | Phase 1 scope; nothing unmasked is stored. |
| 11 | 2026-11-13 | WeKnora request structure | The agent call sends exactly `query`, `agent_id` and `knowledge_base_ids`. `query` is `Subject:<title>.Description:<description>` (masked). `WEKNORA_AGENT_ID` is therefore required. The client's later public messages, when there are any, follow as `.Client follow-up:<message>`. | The structure the owner gave for sending ticket details. |
| 12 | 2026-11-13 | Automated replies sent as an agent | `FRESHDESK_AUTOMATION_AGENTS` (agent e-mails or numeric IDs, comma-separated) lists agents whose public replies are automated. Their replies do not count as an agent reply, so such a ticket stays in the list; they are not sent to WeKnora either. With the setting, each Open / Pending ticket that has a response time needs one extra Freshdesk call when loading. | An automation in the owner's Freshdesk replies under an agent account, which sets the ticket's response time. |
