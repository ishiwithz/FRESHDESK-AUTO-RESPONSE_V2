import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def norm(s: str) -> str:
    return " ".join(s.split())


def load_migration() -> ModuleType:
    path = REPO / "migrations" / "versions" / "0001_initial_schema.py"
    spec = importlib.util.spec_from_file_location("migration_0001", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def spec_schema_sql() -> str:
    text = (REPO / "docs" / "design.md").read_text(encoding="utf-8")
    section = text.split("## 7.", 1)[1]
    match = re.search(r"```sql\n(.*?)```", section, re.DOTALL)
    assert match is not None
    return match.group(1)


def test_migration_0001_is_the_spec_sql_verbatim() -> None:
    mod = load_migration()
    assert norm(mod.SCHEMA_SQL) == norm(spec_schema_sql())


def test_seed_is_absence() -> None:
    mod = load_migration()
    assert norm(mod.SEED_SQL) == "INSERT INTO modules (code, name) VALUES ('ABS', 'Absence');"


def test_revision_ids() -> None:
    mod = load_migration()
    assert (mod.revision, mod.down_revision) == ("0001", None)


def test_downgrade_is_refused() -> None:
    mod = load_migration()
    with pytest.raises(RuntimeError, match="never deleted"):
        mod.downgrade()
