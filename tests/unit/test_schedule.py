from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from guide_ingestor.cli import build_scheduler as build_guide
from kb_core.config import Settings
from ticket_ingestor.cli import build_scheduler as build_ticket

COLOMBO = ZoneInfo("Asia/Colombo")
NOW = datetime(2026, 10, 7, 12, 0, tzinfo=COLOMBO)


def next_fire(job: Any) -> datetime | None:
    result: datetime | None = job.trigger.get_next_fire_time(None, NOW)
    return result


def make_settings() -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x")  # type: ignore[call-arg]


@pytest.mark.usefixtures("clean_env")
def test_guide_scan_at_0130_colombo() -> None:
    jobs = build_guide(make_settings()).get_jobs()
    assert [j.id for j in jobs] == ["guide_scan"]
    assert next_fire(jobs[0]) == datetime(2026, 10, 8, 1, 30, tzinfo=COLOMBO)


@pytest.mark.usefixtures("clean_env")
def test_guide_scan_time_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUIDE_SCAN_TIME", "23:15")
    jobs = build_guide(make_settings()).get_jobs()
    assert next_fire(jobs[0]) == datetime(2026, 10, 7, 23, 15, tzinfo=COLOMBO)


@pytest.mark.usefixtures("clean_env")
def test_ticket_jobs() -> None:
    jobs = {j.id: j for j in build_ticket(make_settings()).get_jobs()}
    assert set(jobs) == {"daily_sync", "monthly_cleanup"}
    assert next_fire(jobs["daily_sync"]) == datetime(2026, 10, 8, 2, 0, tzinfo=COLOMBO)
    assert next_fire(jobs["monthly_cleanup"]) == datetime(2026, 11, 1, 3, 0, tzinfo=COLOMBO)


@pytest.mark.usefixtures("clean_env")
def test_stub_jobs_log_and_return(caplog: pytest.LogCaptureFixture) -> None:
    jobs = build_guide(make_settings()).get_jobs() + build_ticket(make_settings()).get_jobs()
    for job in jobs:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert job.func() is None
        assert any(
            r.levelno == logging.WARNING and "not implemented yet" in r.getMessage()
            for r in caplog.records
        )
