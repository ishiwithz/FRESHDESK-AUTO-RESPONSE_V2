from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest

from kb_core.logs import configure_logging


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_json_line_with_extra_fields(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    logging.getLogger("t").info("hello", extra={"run_id": 7, "file": "a.pdf"})
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["msg"] == "hello" and line["level"] == "INFO" and line["logger"] == "t"
    assert line["run_id"] == 7 and line["file"] == "a.pdf" and "ts" in line


def test_level_filters_debug(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("WARNING")
    logging.getLogger("t").info("quiet")
    assert capsys.readouterr().out == ""
