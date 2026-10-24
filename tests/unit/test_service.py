from __future__ import annotations

import logging
import signal
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import typer
from apscheduler.schedulers.background import BackgroundScheduler

from kb_core.service import make_shutdown_handler, not_implemented, run_forever


def test_shutdown_handler_stops_scheduler() -> None:
    fake = Mock()
    make_shutdown_handler(fake)(signal.SIGTERM, None)
    fake.shutdown.assert_called_once_with(wait=False)


def test_not_implemented_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as exc:
        not_implemented("scan", "Phase 2")
    assert exc.value.exit_code == 1
    assert "scan: not implemented yet (Phase 2)" in capsys.readouterr().err


def test_shutdown_handler_ignores_second_signal() -> None:
    scheduler = BackgroundScheduler()
    scheduler.start()
    handler = make_shutdown_handler(scheduler)

    handler(signal.SIGTERM, None)
    handler(signal.SIGTERM, None)  # the scheduler is already stopping: nothing to do

    assert not scheduler.running


def test_run_forever_logs_stopped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(signal, "signal", lambda signum, handler: None)
    scheduler = Mock()
    scheduler.timezone = ZoneInfo("Asia/Colombo")
    scheduler.get_jobs.return_value = []
    scheduler.start.side_effect = lambda: logging.getLogger("kb_core.service").info("running")

    with caplog.at_level(logging.INFO, logger="kb_core.service"):
        run_forever(scheduler, "feedback_service")

    assert [(r.getMessage(), r.__dict__.get("service")) for r in caplog.records] == [
        ("scheduler started", "feedback_service"),
        ("running", None),
        ("scheduler stopped", "feedback_service"),
    ]
