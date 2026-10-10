"""Shared helpers for long-running service containers and CLI stubs."""

from __future__ import annotations

import logging
import signal
from collections.abc import Callable
from datetime import datetime
from types import FrameType
from typing import NoReturn

import typer
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler

log = logging.getLogger(__name__)


def make_shutdown_handler(scheduler: BaseScheduler) -> Callable[[int, FrameType | None], None]:
    def handler(signum: int, frame: FrameType | None) -> None:
        if not scheduler.running:  # a second signal while stopping: nothing more to do
            log.info("shutdown already requested", extra={"signal": signum})
            return
        log.info("shutdown requested", extra={"signal": signum})
        scheduler.shutdown(wait=False)

    return handler


def run_forever(scheduler: BlockingScheduler, service: str) -> None:
    handler = make_shutdown_handler(scheduler)
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
    now = datetime.now(scheduler.timezone)
    jobs = []
    for job in scheduler.get_jobs():
        nxt = job.trigger.get_next_fire_time(None, now)
        jobs.append({"id": job.id, "next_run": nxt.isoformat() if nxt else None})
    log.info("scheduler started", extra={"service": service, "jobs": jobs})
    scheduler.start()
    log.info("scheduler stopped", extra={"service": service})


def not_implemented(command: str, phase: str) -> NoReturn:
    typer.echo(f"{command}: not implemented yet ({phase})", err=True)
    raise typer.Exit(1)
