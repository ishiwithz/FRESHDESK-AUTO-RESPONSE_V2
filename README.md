# PeoplesHR Reply Drafting — V2 (WeKnora)

Drafts replies to open Freshdesk tickets with [WeKnora](https://github.com/Tencent/WeKnora) and posts
them as **private notes**. Team leads review them inside Freshdesk. Nothing is sent to a customer
automatically, and ticket text is masked on our server before it leaves it.

V2 replaces V1's own knowledge base, embeddings and reply drafting with WeKnora. V1 lives in
`FRESHDESK-AUTO-RESPONSE_V1` (tag `v1-final`); see [`docs/v1-history.md`](docs/v1-history.md).

- Design (draft): [`docs/design.md`](docs/design.md) and
  [`docs/architecture-diagram-weknora.svg`](docs/architecture-diagram-weknora.svg)
- Decisions: [`docs/decisions.md`](docs/decisions.md) · Phases: [`docs/build-phases.md`](docs/build-phases.md)

## Setup

You need [uv](https://docs.astral.sh/uv/) (it can install Python 3.12) and a reachable WeKnora.

```powershell
uv sync
copy .env.example .env     # then fill in the values
uv run pytest -q
```

`.env` is git-ignored. Copy only the keys listed in `.env.example`.

## Phase 1: the operator page

```powershell
uv run python -m draft_service serve     # then open http://127.0.0.1:8000
```

The page runs on this machine only (no login). It lists every Open / Pending ticket that has no
agent reply yet, lets you filter by company and open a ticket (title, description, client name,
client company, ticket ID). Loading the list and opening a ticket only read Freshdesk; **Generate** masks the ticket, asks WeKnora's reply agent and shows
the validated draft; **Send as private note** posts it to the ticket as `Hi,` / message /
`AI Assistant`. Nothing is posted without that click.

It needs `FRESHDESK_DOMAIN`, `FRESHDESK_API_KEY`, `WEKNORA_BASE_URL`, `WEKNORA_API_KEY` and
`WEKNORA_KB_ID` and `WEKNORA_AGENT_ID` in `.env`. If an automation replies under an agent account,
list that agent in `FRESHDESK_AUTOMATION_AGENTS` (e-mail or agent ID, comma-separated) so its
replies are not taken for a human reply.
