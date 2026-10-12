import importlib
import sys

import pytest


def test_runs_on_python_312() -> None:
    assert sys.version_info[:2] == (3, 12)


@pytest.mark.parametrize(
    "name", ["kb_core", "guide_ingestor", "ticket_ingestor", "admin_ui", "reply_assistant"]
)
def test_package_imports(name: str) -> None:
    importlib.import_module(name)
