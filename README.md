# PeoplesHR Knowledge Base Services

## What it is

This project turns the PeoplesHR user-guide PDFs into a searchable knowledge base (PostgreSQL with
pgvector). A review portal uses it to draft replies to Freshdesk tickets, which support staff check
and post as private notes. Nothing is ever sent to a customer automatically.

The rules and decisions behind it are in [`docs/design.md`](docs/design.md),
[`docs/decisions.md`](docs/decisions.md) and [`docs/build-phases.md`](docs/build-phases.md).

## Setup

You need Windows, [uv](https://docs.astral.sh/uv/) (it can install Python 3.12 for you) and
PostgreSQL 18.

1. **Install the packages.** From the repository root:

   ```powershell
   uv sync
   ```

2. **Create the database.** PostgreSQL 18 with pgvector, the `kb` role and the empty tables:
   follow [`scripts/README.md`](scripts/README.md). It ends with `uv run alembic upgrade head`
   for later schema changes.

3. **Create your `.env`.** Copy `.env.example` to `.env` and fill in the values below. `.env` is
   git-ignored: never commit it and never paste its values into a chat or a ticket.

   | Setting | What to put |
   | --- | --- |
   | `POSTGRES_PASSWORD` | Letters and digits only. The database setup script gives it to the `kb` role. |
   | `DATABASE_URL` | Leave as in `.env.example` unless PostgreSQL is not on `localhost:5432`. |
   | `OPENAI_API_KEY` | The key of your AI service. |
   | `OPENAI_BASE_URL` | Only if your service is not openai.com. For Azure AI Foundry it is the Azure v1 endpoint, `https://<resource>.openai.azure.com/openai/v1/`. |
   | `EMBEDDING_MODEL` | The embedding model (on Azure: the deployment name). Keep `EMBEDDING_DIMENSIONS=1024`. |
   | `VISION_MODEL` | A model that accepts images. The guide scan uses it to describe the pictures in the guides. |
   | `DRAFT_MODEL` | The model that writes the reply drafts (on Azure: the deployment name). It has no default. |
   | `DRAFT_PRICE_INPUT_PER_MTOK`, `DRAFT_PRICE_OUTPUT_PER_MTOK` | US dollars per million tokens of `DRAFT_MODEL`. They are only for the cost shown on the page and have no defaults: if you leave them out, the page shows no cost. |
   | `FRESHDESK_DOMAIN` | Your Freshdesk address, for example `yourcompany.freshdesk.com`. |
   | `FRESHDESK_API_KEY` | A Freshdesk API key. The portal reads tickets with it and posts one private note when a reviewer approves or rejects a draft. |
   | `REPLY_COMPANIES` | The Freshdesk companies the portal may show, by exact name, comma-separated. For the demo and the first pilot weeks: `Freshdesk Auto Response`. Any other company is refused. |

   The other settings in `.env.example` have working defaults. `REPLY_UI_PORT` (default 8090) and
   `REPLY_DATA_DIR` (default `./data/reply_assistant`) change where the portal listens and keeps
   its files.

## Load the guides

The guides are PDFs in `data/user-guides/` (git-ignored), one folder per module. To add a guide,
copy its PDF into the folder of its module, for example
`data/user-guides/Absence Management/HBS-HRM-ABS-UGD.pdf`, then run the scan. The file name must
start with `HBS-HRM-` or `HRM-HBS-` and the module code; a file named otherwise is skipped and
shows up as `skipped` in the scan result.

```powershell
uv run python -m guide_ingestor scan
```

The first scan takes about 1 to 2 hours and costs AI calls. Later scans only pick up new, changed
and removed files. `scripts/README.md` ("First load") explains the output and what to do when a
guide fails. To check that search works:

```powershell
uv run python -m guide_ingestor search "leave balance not showing" --company 42
```

To scan every night instead (at `GUIDE_SCAN_TIME`, 01:30 by default), leave
`uv run python -m guide_ingestor serve` running.

## Run the review portal

```powershell
uv run python -m reply_assistant serve
```

Open <http://127.0.0.1:8090> in a browser on the same computer. Press Ctrl+C in the window to stop.
The page has no login yet (logins come with Phase 4b) and answers only on this computer, so
nobody else can reach it.

For a dry run in the terminal that writes nothing to Freshdesk, print the masked text of the
first tickets of last week (no AI call) with:

```powershell
uv run python -m reply_assistant draft --mask-only
```

Without `--mask-only` it also prints the draft. `--week <Monday, yyyy-mm-dd>` and `--limit <number>`
choose the week and how many tickets.

The portal keeps its files in `data/reply_assistant/` (git-ignored): `state.json` (tickets and
drafts), `reviews.jsonl` (one line per finished review) and `audit.jsonl` (every note posted to
Freshdesk). They hold masked text only, but they come from client tickets: do not share them.

**Start the pilot from zero.** The accuracy figures come from `reviews.jsonl`, and tests with the
portal (or the demo version) leave lines in it. Before the first pilot review, stop the portal and
move the file aside, for example rename `data/reply_assistant/reviews.jsonl` to
`reviews-2026-10-14.jsonl`. Leave `audit.jsonl` and `state.json` where they are: they stop a note
from being posted twice.

## For pilot reviewers

The pilot runs for 2 weeks or until about 300 tickets are reviewed. You check the AI's drafts. The
AI never writes to a customer, and whatever you post is a **private note**: only your colleagues
can see it.

### Get the tickets and the drafts

1. Choose the company and the week at the top of the page, then click **Fetch**. It loads the
   tickets that were created that week and are Open or Pending. The week starts on Monday; the
   page starts with last week. Fetch only reads Freshdesk.
2. Click **Draft all**. The AI writes a draft for every ticket that needs one, one after another.
   The page refreshes by itself while it works. For a single ticket use **Draft this ticket**.
   Before a ticket goes to the AI, names, e-mail addresses, numbers and similar details are
   replaced by placeholders such as `<EMPLOYEE_ID_1>`. Open *Show masked text* on a ticket to see
   exactly what the AI receives.

The list on the left shows each ticket and where it stands:

| Shown | Meaning |
| --- | --- |
| Not drafted | Fetched, no draft yet. |
| Waiting on client | The last public message is ours, so there is nothing to answer. |
| Draft ready (High, Check or Low) | A draft is waiting for your review. See *Confidence* below. |
| Changed — draft again | The ticket changed after the draft was made, for example the client wrote again. Click **Draft again**. |
| Draft failed | The AI call failed. Click **Draft again**. |
| Reviewed → Posted | You reviewed it and the note is in Freshdesk. |
| Post failed | The note did not reach Freshdesk. See *When something goes wrong*. |

### Read the conversation, then the draft

Click a ticket. On the left is the **client conversation**: the public messages, oldest first.
Private notes are not shown. Attachments are not read by the AI; if one matters, open the ticket
in Freshdesk.

On the right is the draft. Every draft has the same shape: `Hi,` at the top, the answer, and
`AI Auto Reply Agent` at the bottom. Around the draft you see:

- **Confidence**: *high* (the guides answer it directly), *check* (partly covered, or the AI had
  to assume something) or *low* (the guides do not cover it). A low draft needs the most care.
- **Guide sections**: the guide pages the answer is based on. Check the answer against them.
- **Asked the client for**: details the draft asks the client to send.
- **Note for engineer**: what the AI is unsure about.
- **Check these values**: a value that is in the draft but was not in the ticket, usually an
  example. Make sure it is not presented as the client's real data.

If the page says **Approve blocked**, the draft contains personal data from the ticket or a
placeholder that does not belong there. Edit the draft or reject it. If it says **No usable
draft**, the AI gave nothing to post, so there is no Approve button: reject it (the reason is
already filled in) and write the reply yourself in the second box.

### Approve, or reject

**To approve:** read the text in the box. It is the whole reply, from `Hi,` to the signature, and
you can change anything. Use `**text**` for bold, and start lines with `- ` or `1. ` for a list.
Then click **Approve and post as private note**. Click once and wait for the page to reload.

**To reject:** scroll to *Reject this draft*. Write why the draft is wrong (required), and write
the correct reply in the second box (required). Your reply is posted exactly as you type it: the
page adds and removes nothing. Then click **Reject and post my reply**. The reason is for the
team to learn from; personal details in it are hidden before it is saved.

The page refuses a reply that is empty, that has nothing between `Hi,` and the signature, or that
still holds a `<...>` placeholder. Replace the placeholder with the real value or delete it.

Each ticket is reviewed once. When you are done the ticket shows its rating and the note id, and
the box is closed. **Draft again** replaces the draft and anything you changed in the box (the page
asks first). It is not available after a review. A reviewed ticket stays posted when you fetch
another company or week: it stays in the list, and fetching its company again never loads it as a
new ticket, so its note is never posted twice.

### The ratings

You do not pick a rating. The button you press sets it:

- **Approved as-is**: you approved the draft without changing it. Line breaks and spaces at the
  end of a line do not count as changes.
- **Approved with edits**: you changed the text and then approved it.
- **Rejected**: you rejected the draft, gave a reason and posted your own reply.

These ratings are the accuracy figure of the pilot.

### Demo tickets

Click **+ Demo ticket** at the top of the list to try the page without Freshdesk. Type a title and
a description as a client would (name, e-mail and attachment names are optional; attachments are
only listed, never read) and click **Generate reply**. A demo ticket is masked and drafted like a
real one, and you can approve or reject it (*not posted*). It never goes to Freshdesk and it is
gone when the page restarts. Its review is counted apart from the real ones.

### The accuracy line and `reviews.csv`

The line under the buttons reads, for example:

`Pilot: 40 reviewed · as-is 55% · with edits 30% · rejected 15% · Demo: 6 reviewed · reviews.csv`

The first figures are for real tickets only: how many were reviewed and the share of each rating.
Demo reviews are counted separately, at the end of the line. The shares show a dash until the
first review.

**reviews.csv** (the link on the same line) downloads one row per finished review, which you can
open in Excel: time, ticket number, demo or not, rating, draft version, kind, confidence, the
reason (with personal details hidden), the note id and the cost. It never holds the ticket text or
your reply.

### When something goes wrong

- **A red message at the top of the page** tells you what to do. Read it first.
- **Post failed**: the note did not reach Freshdesk. Click **Retry posting**; your review is kept.
- **Post failed after the page restarted**: your text is gone and it is not known whether the note
  arrived. Open the ticket in Freshdesk and look for the note. Only then click **Review again**
  and do the review once more.
- **The page restarted**: it says a ticket is not loaded and shows its masked text until you click
  **Fetch** again. Drafts are kept unless the ticket changed. Tickets already posted stay posted.
- **Please wait: ...** another job is running. Wait for the page to refresh.

## Search eval

The eval measures how well the guide search finds the right guide section for a question. It tells
you, for a rejected draft, whether the search or the drafting was at fault.

1. Copy `tests/eval/questions.example.yaml` to `data/eval/questions.yaml`. The `data/eval/` folder
   is git-ignored, so real questions never reach the repository. The example file explains the
   format: a question, and part of the heading of the guide section that should answer it.
2. Write your questions in general words, without client names or personal data.
3. Run it:

   ```powershell
   uv run python -m tests.eval.run
   ```

It prints, for each question number, the rank of the first correct section (or "not in top 5"),
then recall@5 and the mean first-correct rank. Options: `--questions <file>`, `--k <number>`,
`--out <folder>`. It is a script, not part of `pytest`, because it calls the embedding model (one
call per question). Each run is saved in `data/eval/runs/` with question numbers, ranks and
section labels only, never the question text, so runs can be compared over time.

## Tests and checks

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy kb_core guide_ingestor ticket_ingestor admin_ui reply_assistant
uv run pytest -q
```

`pytest -q` runs the unit tests; none of them calls the AI service or Freshdesk. The integration
tests need the throwaway test database (`docker compose up -d postgres`, then
`uv run pytest -q tests/integration`). Add `--offline` after `uv run` when the network is flaky.

## Rules in short

The full list is in [`CLAUDE.md`](CLAUDE.md).

- Freshdesk is read-only, except one private note when a reviewer approves or rejects a draft.
- Ticket text is masked before it reaches the AI model or the database.
- Only Closed tickets go into the knowledge base (Phase 5); private notes and attachments are ignored.
- Knowledge-base rows are never deleted, only made inactive.
- No real personal or ticket data and no secrets in the repository. Secrets live in `.env`.
