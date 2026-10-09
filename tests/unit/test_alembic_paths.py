from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

REPO = Path(__file__).resolve().parents[2]


def test_alembic_ini_resolves_from_any_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = Config(str(REPO / "alembic.ini"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0001"]
