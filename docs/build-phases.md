# Build phases — V2

Each phase is planned in plan mode, approved by the project owner, built with its
tests, and reported before the next one starts. Later phases are
added here when the owner decides them.

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | Repo bootstrap from V1: strip V1 knowledge base, search and portal; keep masking and the Freshdesk client | done |
| 1 | Operator page on 127.0.0.1: load Open / Pending tickets with no agent reply, company filter, ticket details; draft with WeKnora (one KB); send the private note (`Hi,` / message / `AI Assistant`) | built and tested with fakes; live check with the owner's `.env` pending |
| 2 | Automatic private notes for the companies in `AUTO_DRAFT_COMPANIES`: every 15 minutes, new tickets carrying the automated acknowledgement are drafted; clean drafts are posted, the rest wait under Needs attention on the page (decision 20) | built and tested with fakes; live check pending |
