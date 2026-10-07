"""Ticket ingestor CLI."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from kb_core.config import Settings, get_settings
from kb_core.logs import configure_logging
from kb_core.service import not_implemented, run_forever

app = typer.Typer(help="Ticket ingestor.", no_args_is_help=True)
log = logging.getLogger(__name__)

_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def scheduled_sync() -> None:
    log.warning("daily sync not implemented yet")


def scheduled_cleanup() -> None:
    log.warning("monthly cleanup not implemented yet")


def build_scheduler(settings: Settings) -> BlockingScheduler:
    tz = ZoneInfo(settings.tz)
    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(
        scheduled_sync,
        CronTrigger(
            hour=settings.daily_sync_time.hour,
            minute=settings.daily_sync_time.minute,
            timezone=tz,
        ),
        id="daily_sync",
    )
    scheduler.add_job(
        scheduled_cleanup,
        CronTrigger(day=settings.cleanup_day_of_month, hour=3, minute=0, timezone=tz),
        id="monthly_cleanup",
    )
    return scheduler


def _check_month(value: str | None) -> str | None:
    if value is not None and not _MONTH.match(value):
        raise typer.BadParameter("expected YYYY-MM")
    return value


@app.command()
def serve() -> None:
    """Run the daily sync and monthly cleanup scheduler."""
    s = get_settings()
    configure_logging(s.log_level)
    run_forever(build_scheduler(s), "ticket_ingestor")


@app.command()
def sync(
    date: Annotated[datetime | None, typer.Option("--date", formats=["%Y-%m-%d"])] = None,
) -> None:
    """Sync closed tickets for a day."""
    not_implemented("sync", "Phase 4")


@app.command()
def ticket(
    ticket_id: int = typer.Argument(..., metavar="ID"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Process a single ticket."""
    not_implemented("ticket", "Phase 4")


@app.command()
def cleanup() -> None:
    """Run the clean-up now."""
    not_implemented("cleanup", "Phase 4")


@app.command()
def backfill(
    from_month: str | None = typer.Option(None, "--from", callback=_check_month),
) -> None:
    """Backfill history (disabled)."""
    typer.echo("backfill is not enabled", err=True)
    raise typer.Exit(1)
