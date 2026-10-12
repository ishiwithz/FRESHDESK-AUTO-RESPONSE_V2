"""Reply assistant CLI: the review page, and a dry run that never writes to Freshdesk."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from kb_core.ai import AIClient, get_ai_client
from kb_core.config import Settings, get_settings
from kb_core.db import connect
from kb_core.logs import configure_logging
from kb_core.masking import MaskSession, PiiMasker, get_masker
from kb_core.search import Hit, search
from reply_assistant import drafting
from reply_assistant.desk import Desk
from reply_assistant.freshdesk import FreshdeskClient
from reply_assistant.tickets import Directory, last_monday, load_ticket, week_ticket_ids

app = typer.Typer(help="Reply assistant (management demo).", no_args_is_help=True)
log = logging.getLogger(__name__)


def make_searcher(settings: Settings, ai: AIClient | None = None) -> drafting.Searcher:
    def searcher(text: str, company_id: int, session: MaskSession) -> list[Hit]:
        client = ai or get_ai_client(settings)
        with connect(autocommit=True) as conn:
            result = search(
                text,
                company_id,
                None,
                k_guides=drafting.K_GUIDES,
                k_tickets=0,
                conn=conn,
                ai=client,
                masker=session,
                settings=settings,
            )
        return result.guides

    return searcher


def make_masker(settings: Settings) -> PiiMasker:
    with connect(autocommit=True) as conn:
        return get_masker(conn, settings=settings)


def build_desk(settings: Settings) -> Desk:
    return Desk(
        settings,
        freshdesk=lambda: FreshdeskClient(settings),
        ai=lambda: get_ai_client(settings),
        masker=lambda: make_masker(settings),
        searcher=make_searcher(settings),
    )


@app.command()
def serve() -> None:
    """Open the review page on http://127.0.0.1:REPLY_UI_PORT."""
    import uvicorn

    from reply_assistant.web import create_app

    settings = get_settings()
    configure_logging(settings.log_level)
    port = settings.reply_ui_port
    typer.echo(f"Reply assistant on http://127.0.0.1:{port}")
    uvicorn.run(create_app(build_desk(settings), port=port), host="127.0.0.1", port=port)


@app.command()
def draft(
    week: Annotated[
        datetime | None, typer.Option("--week", formats=["%Y-%m-%d"], help="Monday of the week")
    ] = None,
    mask_only: Annotated[bool, typer.Option("--mask-only", help="No AI call at all")] = False,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 3,
) -> None:
    """Dry run for the demo company: print the masked text, the hits and the draft. No writes."""
    settings = get_settings()
    configure_logging(settings.log_level)
    today = datetime.now(ZoneInfo(settings.tz)).date()
    monday: date = week.date() if week else last_monday(today)
    client = FreshdeskClient(settings)
    try:
        companies = client.companies_named(settings.reply_companies)
        if not companies:
            typer.echo("No Freshdesk company matches REPLY_COMPANIES", err=True)
            raise typer.Exit(1)
        masker = make_masker(settings)
        directory = Directory(client)
        for company in companies:
            ids = week_ticket_ids(client, company, monday, settings.tz)
            typer.echo(f"{company.name} ({company.id}): {len(ids)} open/pending tickets")
            for ticket_id in ids[:limit]:
                view = load_ticket(client, directory, ticket_id, company)
                prepared = drafting.prepare(view, masker)
                typer.echo(f"\n=== #{view.id} masked ===\n{prepared.conversation.text}")
                if view.waiting_on_client:
                    typer.echo("(waiting on client: not drafted)")
                    continue
                if mask_only:
                    continue
                made = drafting.draft(
                    prepared, get_ai_client(settings), make_searcher(settings), settings
                )
                typer.echo(f"--- draft ({made.confidence}, {made.kind}) ---\n{made.masked_reply}")
                typer.echo(f"sections: {made.sections}\nblocked: {made.blocked}")
    finally:
        client.close()
