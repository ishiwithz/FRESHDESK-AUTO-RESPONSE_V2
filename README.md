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
