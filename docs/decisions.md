# Decisions

Choices made where `docs/design.md` is silent or ambiguous, each confirmed with the project owner.
Newest at the bottom. If a decision changes the spec itself, the spec is amended too.

| # | Date | Topic | Decision | Why |
| --- | --- | --- | --- | --- |
| 1 | 2026-10-24 | V2 as a new repo | V2 is a separate repo seeded from V1 (history kept, V1 tagged `v1-final`), not an `.env` switch inside V1. | The flows differ (WeKnora does retrieval and drafting in one call; no portal or logins), so a toggle would double the code paths and rules. |
| 2 | 2026-10-24 | What V2 keeps from V1 | `kb_core.masking`, config, logging, scheduler helpers and the Freshdesk client. | These are independent of the V1 knowledge base. |
