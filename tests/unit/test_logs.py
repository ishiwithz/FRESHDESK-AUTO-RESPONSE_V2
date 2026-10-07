from __future__ import annotations

import json
import logging

import pytest

from kb_core.logs import configure_logging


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
