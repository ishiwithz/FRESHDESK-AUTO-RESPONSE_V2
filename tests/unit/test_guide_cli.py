"""Guide ingestor commands and the scheduled scan job (no database, no OpenAI)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest
from typer.testing import CliRunner

import guide_ingestor.cli as cli
from guide_ingestor.naming import DuplicateGuideError
from guide_ingestor.scan import ScanSummary
from kb_core.config import Settings
from tests.support.fake_ai import FakeAI

runner = CliRunner()


def _refuse(*args: object, **kwargs: object) -> Any:
    raise AssertionError("must not be called")


@pytest.fixture
def settings(tmp_path: Path, clean_env: None) -> Settings:
    (tmp_path / "guides").mkdir()
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://unused",
        guides_dir=tmp_path / "guides",
        images_dir=tmp_path / "images",
    )


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Settings:
    """CLI wired to the test settings; logging untouched; nothing real can be created."""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)
    monkeypatch.setattr(cli, "get_ai_client", lambda s: FakeAI())
    monkeypatch.setattr(cli, "PyMuPdf4LlmParser", Mock)
    monkeypatch.setattr(cli, "connect", _refuse)
    return settings


def test_scheduler_jobs_have_misfire_and_coalesce(settings: Settings) -> None:
    jobs = cli.build_scheduler(settings).get_jobs()
    assert [job.id for job in jobs] == ["guide_scan"]
    for job in jobs:
        assert job.misfire_grace_time == 3600
        assert job.coalesce is True


def test_scheduled_scan_logs_and_survives_db_error(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(*args: object, **kwargs: object) -> Any:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(cli, "connect", refused)
    [job] = cli.build_scheduler(wired).get_jobs()

    with caplog.at_level(logging.ERROR, logger="guide_ingestor.cli"):
        assert job.func(*job.args, **job.kwargs) is None

    [record] = [r for r in caplog.records if r.getMessage() == "guide scan failed"]
    assert record.exc_info is not None and record.exc_info[0] is psycopg.OperationalError


def test_scan_without_guides_folder_exits_2(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = wired.guides_dir / "nope"
    monkeypatch.setattr(
        cli, "get_settings", lambda: wired.model_copy(update={"guides_dir": missing})
    )
    monkeypatch.setattr(cli, "get_ai_client", _refuse)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 2
    assert f"Guides folder not found: {missing}" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(("failed", "exit_code"), [(0, 0), (2, 1)])
def test_scan_prints_the_summary(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, failed: int, exit_code: int
) -> None:
    conn = Mock()
    monkeypatch.setattr(cli, "connect", lambda dsn, autocommit: conn)
    calls: list[tuple[Any, ...]] = []

    def fake_scan(*args: Any) -> ScanSummary:
        calls.append(args)
        return ScanSummary(
            indexed=3, unchanged=40, inactivated=1, skipped=2, failed=failed, run_id=7
        )

    monkeypatch.setattr(cli, "run_scan", fake_scan)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == exit_code
    assert (
        result.stdout
        == f"indexed=3 unchanged=40 inactivated=1 skipped=2 failed={failed} run_id=7\n"
    )
    [(used_conn, used_settings, ai, _parser)] = calls
    assert used_conn is conn and used_settings is wired and isinstance(ai, FakeAI)
    conn.close.assert_called_once_with()


def test_scan_reports_duplicate_guides(wired: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "connect", lambda dsn, autocommit: Mock())

    def duplicate(*args: Any) -> ScanSummary:
        raise DuplicateGuideError("two guides share the file name 'X.pdf': A/X.pdf and B/X.pdf")

    monkeypatch.setattr(cli, "run_scan", duplicate)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 1
    assert "two guides share the file name 'X.pdf'" in result.stderr


def test_serve_verifies_models_before_scheduling_and_does_not_connect(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []

    class Recording(FakeAI):
        def verify_models(self, *, probe_vision: bool = False) -> None:
            events.append(("verify", probe_vision))

    monkeypatch.setattr(cli, "get_ai_client", lambda s: Recording())
    monkeypatch.setattr(cli, "run_forever", lambda scheduler, service: events.append(service))

    result = runner.invoke(cli.app, ["serve"])

    assert result.exit_code == 0, result.output
    assert events == [("verify", True), "guide_ingestor"]
