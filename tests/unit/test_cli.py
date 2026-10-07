from __future__ import annotations

import pytest
import typer
from typer.testing import CliRunner

from admin_ui.cli import app as admin
from guide_ingestor.cli import app as guide
from ticket_ingestor.cli import app as ticket

runner = CliRunner()


@pytest.mark.parametrize(
    ("app", "commands"),
    [
        (guide, ["serve", "scan", "search"]),
        (ticket, ["serve", "sync", "ticket", "cleanup", "backfill"]),
        (admin, ["serve", "reset-admin-password"]),
    ],
)
def test_help_lists_commands(app: typer.Typer, commands: list[str]) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in commands:
        assert command in result.output


@pytest.mark.parametrize(
    ("app", "args", "phase"),
    [
        (guide, ["scan"], "Phase 2"),
        (
            guide,
            ["search", "leave balance not showing", "--company", "42", "--module", "ABS"],
            "Phase 2",
        ),
        (ticket, ["sync"], "Phase 4"),
        (ticket, ["sync", "--date", "2026-10-06"], "Phase 4"),
        (ticket, ["ticket", "12345", "--dry-run"], "Phase 4"),
        (ticket, ["cleanup"], "Phase 4"),
        (admin, ["serve"], "Phase 2b"),
        (admin, ["reset-admin-password"], "Phase 2b"),
    ],
)
def test_stub_commands_exit_1(app: typer.Typer, args: list[str], phase: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert f"not implemented yet ({phase})" in result.output


@pytest.mark.parametrize("args", [["backfill"], ["backfill", "--from", "2026-01"]])
def test_backfill_not_enabled(args: list[str]) -> None:
    result = runner.invoke(ticket, args)
    assert result.exit_code == 1
    assert "backfill is not enabled" in result.output


@pytest.mark.parametrize(
    ("app", "args"),
    [
        (ticket, ["sync", "--date", "2026-13-01"]),
        (ticket, ["backfill", "--from", "2026-1"]),
        (ticket, ["ticket", "abc"]),
        (guide, ["search"]),
    ],
)
def test_usage_errors_exit_2(app: typer.Typer, args: list[str]) -> None:
    assert runner.invoke(app, args).exit_code == 2
