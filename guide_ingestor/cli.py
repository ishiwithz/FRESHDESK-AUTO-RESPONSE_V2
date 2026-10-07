"""Guide ingestor CLI."""

from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

import typer
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from kb_core.config import Settings, get_settings
from kb_core.logs import configure_logging
from kb_core.service import not_implemented, run_forever

app = typer.Typer(help="Guide ingestor.", no_args_is_help=True)
log = logging.getLogger(__name__)


def scheduled_scan() -> None:
    log.warning("guide scan not implemented yet")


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
        id="guide_scan",
    )
    return scheduler


@app.command()
def serve() -> None:
    """Run the nightly guide scan scheduler."""
    s = get_settings()
    configure_logging(s.log_level)
    run_forever(build_scheduler(s), "guide_ingestor")


@app.command()
def scan() -> None:
    """Scan the guides folder now."""
    not_implemented("scan", "Phase 2")


@app.command()
def search(
    text: str,
    company: int | None = typer.Option(None, "--company"),
    module: str | None = typer.Option(None, "--module"),
) -> None:
    """Search the knowledge base."""
    not_implemented("search", "Phase 2")
