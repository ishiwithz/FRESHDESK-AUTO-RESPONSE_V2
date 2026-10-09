import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_store_and_search_never_delete() -> None:
    for name in ["kb_core/store.py", "kb_core/search.py"]:
        path = REPO / name
        if path.exists():
            assert not re.search(r"\bDELETE\b", path.read_text(), re.IGNORECASE), name
