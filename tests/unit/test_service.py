from __future__ import annotations

import signal
from unittest.mock import Mock

import pytest
import typer

from kb_core.service import make_shutdown_handler, not_implemented


def test_shutdown_handler_stops_scheduler() -> None:
    fake = Mock()
    make_shutdown_handler(fake)(signal.SIGTERM, None)
    fake.shutdown.assert_called_once_with(wait=False)


def test_not_implemented_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as exc:
        not_implemented("scan", "Phase 2")
    assert exc.value.exit_code == 1
    assert "scan: not implemented yet (Phase 2)" in capsys.readouterr().err
