"""Guide ingestor CLI."""

from __future__ import annotations

import logging
from contextlib import closing
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from guide_ingestor.naming import DuplicateGuideError
from guide_ingestor.pdf_parse import PyMuPdf4LlmParser
from guide_ingestor.present import format_results
from guide_ingestor.scan import (
    GuidesFolderMissingError,
    MassRemovalError,
    Rebuild,
    ScanSummary,
    UnknownModuleError,
    require_guides_dir,
    run_scan,
)
from kb_core.ai import AIClient, AIError, get_ai_client
from kb_core.config import MissingSettingError, Settings, get_settings
from kb_core.db import connect
from kb_core.logs import configure_logging
from kb_core.masking import ClientPatternsError, MaskingUnavailableError
from kb_core.search import search as search_kb
from kb_core.service import run_forever

app = typer.Typer(help="Guide ingestor.", no_args_is_help=True)
log = logging.getLogger(__name__)

MISFIRE_GRACE_SECONDS = 3600  # a scan missed by up to an hour (host asleep, restart) still runs


def _scan_now(
    settings: Settings,
    *,
    ai: AIClient | None = None,
    allow_removals: bool = False,
    rebuild: Rebuild | None = None,
) -> ScanSummary:
    """One scan on its own autocommit connection (decision 23). The scheduled job never allows
    mass removals and never rebuilds (decisions 60, 61)."""
    ai = ai or get_ai_client(settings)
    with closing(connect(settings.database_url, autocommit=True)) as conn:
        return run_scan(
            conn,
            settings,
            ai,
            PyMuPdf4LlmParser(),
            allow_removals=allow_removals,
            rebuild=rebuild,
        )


def scheduled_scan(settings: Settings) -> None:
    """The `guide_scan` job. It connects for this run only and logs any error instead of raising
    it, so a database or AI outage costs one run and the scheduler tries again next time (R6)."""
    try:
        _scan_now(settings)
    except Exception:
        log.exception("guide scan failed", extra={"job": "guide_scan"})


def build_scheduler(settings: Settings) -> BlockingScheduler:
    tz = ZoneInfo(settings.tz)
    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(
        scheduled_scan,
        CronTrigger(
            hour=settings.guide_scan_time.hour,
            minute=settings.guide_scan_time.minute,
            timezone=tz,
        ),
        args=[settings],
        id="guide_scan",
        misfire_grace_time=MISFIRE_GRACE_SECONDS,
        coalesce=True,
    )
    return scheduler


def _checked_ai(settings: Settings) -> AIClient:
    """The AI client after the model check with the vision probe, as `serve` does (decision 62):
    a wrong model or key stops the scan before any guide is parsed (exit 2)."""
    try:
        ai = get_ai_client(settings)
        ai.verify_models(probe_vision=True)
    except (AIError, MissingSettingError) as exc:
        typer.echo(f"Model check failed: {exc}", err=True)
        raise typer.Exit(2) from None
    return ai


def _rebuild_selection(codes: list[str] | None) -> Rebuild:
    """Every guide, or the guides of these module codes (case-insensitive)."""
    modules = frozenset(code.strip().upper() for code in codes or [] if code.strip())
    return Rebuild(modules or None)


@app.command()
def serve() -> None:
    """Run the nightly guide scan scheduler."""
    s = get_settings()
    configure_logging(s.log_level)
    get_ai_client(s).verify_models(probe_vision=True)  # decision 28; no database at start-up
    run_forever(build_scheduler(s), "guide_ingestor")


@app.command()
def scan(
    allow_removals: bool = typer.Option(
        False,
        "--allow-removals",
        help="Inactivate removed guides even when more than half of the active guides are gone.",
    ),
    rebuild: bool = typer.Option(
        False,
        "--rebuild",
        help="Build a new version of the guides even when unchanged (cached image descriptions "
        "are reused).",
    ),
    guide: Annotated[
        list[str] | None,
        typer.Option(
            "--guide",
            metavar="CODE",
            help="With --rebuild: only the guides of this module code, country variants "
            "included (repeatable, any case).",
        ),
    ] = None,
) -> None:
    """Scan the guides folder now."""
    s = get_settings()
    configure_logging(s.log_level)
    if guide and not rebuild:
        typer.echo("--guide selects guides to rebuild; use it with --rebuild.", err=True)
        raise typer.Exit(2)
    try:
        require_guides_dir(s.guides_dir)
    except GuidesFolderMissingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    ai = _checked_ai(s)
    selection = _rebuild_selection(guide) if rebuild else None
    try:
        summary = _scan_now(s, ai=ai, allow_removals=allow_removals, rebuild=selection)
    except UnknownModuleError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    except (DuplicateGuideError, MassRemovalError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"indexed={summary.indexed} unchanged={summary.unchanged} "
        f"inactivated={summary.inactivated} skipped={summary.skipped} "
        f"failed={summary.failed} run_id={summary.run_id}"
    )
    if summary.failed:
        raise typer.Exit(1)


@app.command()
def search(
    text: str,
    company: int | None = typer.Option(None, "--company"),
    module: str | None = typer.Option(None, "--module"),
) -> None:
    """Search the knowledge base."""
    s = get_settings()
    configure_logging(s.log_level)
    ai = get_ai_client(s)
    try:
        with closing(connect(s.database_url, autocommit=True)) as conn:
            result = search_kb(text, company, module, conn=conn, ai=ai, settings=s)
    except MaskingUnavailableError:
        typer.echo(
            "Search needs the spaCy model en_core_web_lg for masking; run `uv sync` to install it.",
            err=True,
        )
        raise typer.Exit(2) from None
    except ClientPatternsError as exc:  # the message names a setting or a position, never a regex
        typer.echo(f"Search cannot load the masking client patterns: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(format_results(result))
