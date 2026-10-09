import logging

from kb_core.logs import JsonFormatter


def test_no_json_handler_left_on_root() -> None:
    assert not [h for h in logging.getLogger().handlers if isinstance(h.formatter, JsonFormatter)]
