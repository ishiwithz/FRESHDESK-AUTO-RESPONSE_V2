from unittest.mock import Mock

import pytest

from kb_core.db import connect, sqlalchemy_url
from tests.support.testdb import build_test_dsn, require_test_db_name


@pytest.mark.parametrize(
    "raw",
    [
        "postgresql://kb:pw@h:5433/kb",
        "postgres://kb:pw@h:5433/kb",
        "postgresql+psycopg://kb:pw@h:5433/kb",
    ],
)
def test_sqlalchemy_url(raw: str) -> None:
    assert sqlalchemy_url(raw) == "postgresql+psycopg://kb:pw@h:5433/kb"


def test_sqlalchemy_url_rejects_other_schemes() -> None:
    with pytest.raises(ValueError):
        sqlalchemy_url("mysql://kb:pw@h/kb")


def test_test_dsn_from_parts() -> None:
    assert (
        build_test_dsn({"POSTGRES_PASSWORD": "pw", "POSTGRES_PORT": "5433"})
        == "postgresql://kb:pw@127.0.0.1:5433/kb_test"
    )
    assert build_test_dsn({"POSTGRES_PASSWORD": "pw"}).endswith("@127.0.0.1:5432/kb_test")
    assert (
        build_test_dsn({"TEST_DATABASE_URL": "postgresql://a:b@c:1/x_test"})
        == "postgresql://a:b@c:1/x_test"
    )


def test_require_test_db_name_refuses_real_db() -> None:
    assert require_test_db_name("postgresql://kb:pw@127.0.0.1:5433/kb_test") == "kb_test"
    for bad in [
        "postgresql://kb:pw@127.0.0.1:5433/kb",
        "postgresql://kb:pw@h:1/kb_testing",
        "postgresql://kb:pw@h:1/postgres",
    ]:
        with pytest.raises(ValueError):
            require_test_db_name(bad)


def test_connect_closes_connection_when_vector_registration_fails(monkeypatch) -> None:
    fake_conn = Mock()
    monkeypatch.setattr("kb_core.db.psycopg.connect", lambda *a, **k: fake_conn)
    monkeypatch.setattr("kb_core.db.register_vector", Mock(side_effect=RuntimeError("no vector")))
    with pytest.raises(RuntimeError, match="no vector"):
        connect("postgresql://kb:pw@h:5433/kb_test")
    fake_conn.close.assert_called_once()


def test_connect_passes_autocommit_to_psycopg(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_connect(*args: object, **kwargs: object) -> Mock:
        seen.update(kwargs)
        return Mock()

    monkeypatch.setattr("kb_core.db.psycopg.connect", fake_connect)
    monkeypatch.setattr("kb_core.db.register_vector", Mock())
    connect("postgresql://kb:pw@h:5433/kb_test", autocommit=True)
    assert seen["autocommit"] is True
    connect("postgresql://kb:pw@h:5433/kb_test")
    assert seen["autocommit"] is False
