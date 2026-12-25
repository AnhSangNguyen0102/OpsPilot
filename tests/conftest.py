from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from opspilot.db.session import session_factory

ROOT = Path(__file__).parents[1]


def alembic_config(url: str) -> Config:
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    # Keep pytest's log capture: fileConfig would replace the root handlers.
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """A fresh SQLite database built by the Alembic migrations, not by create_all."""
    url = f"sqlite:///{(tmp_path / 'opspilot.sqlite3').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def session(db_url: str) -> Iterator[Session]:
    with session_factory(db_url)() as s:
        yield s
