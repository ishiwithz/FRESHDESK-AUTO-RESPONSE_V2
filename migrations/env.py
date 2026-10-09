import os

from alembic import context
from sqlalchemy import create_engine, pool

from kb_core.config import get_settings
from kb_core.db import sqlalchemy_url
from kb_core.logs import configure_logging

config = context.config
target_metadata = None

if config.attributes.get("configure_logging", True):
    configure_logging(os.environ.get("LOG_LEVEL", "INFO").strip().upper())


def _url() -> str:
    return config.get_main_option("sqlalchemy.url") or sqlalchemy_url(get_settings().database_url)


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
