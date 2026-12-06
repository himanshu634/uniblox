import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_session
from app.domain.config import get_settings
from app.main import app
from app.models import Base, Product

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """The test database, rebuilt from the migrations once per run.

    Going down to base and back up also checks that the downgrade works.
    """
    url = get_settings().test_database_url
    alembic_cfg = Config(toml_file=ROOT / "pyproject.toml")
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(
        url,
        # Room for the concurrency tests, where every waiting request holds a connection.
        pool_size=20,
        # A test that leaves a lock behind fails after 5 seconds instead of hanging.
        connect_args={"options": "-c lock_timeout=5000"},
    )
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """A session on the test database. Tests commit for real; every table is emptied after.

    Commit setup writes before calling the API, or the API waits on this session's locks.
    Call db.expire_all() before reading what the API changed.
    """
    with Session(engine) as session:
        yield session
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def client(engine: Engine, db: Session) -> Iterator[TestClient]:
    """The API, with every request's session on the test database."""
    sessions = sessionmaker(engine, expire_on_commit=False)

    def test_session() -> Iterator[Session]:
        with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = test_session
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def make_product(db: Session) -> Callable[..., Product]:
    def make(name: str = "Mug", unit_price_cents: int = 1000, stock: int = 10) -> Product:
        product = Product(name=name, unit_price_cents=unit_price_cents, stock=stock)
        db.add(product)
        db.commit()
        return product

    return make


@pytest.fixture
def wait_until_blocked(engine: Engine) -> Callable[[int], None]:
    """Wait until `count` database sessions are blocked on a lock, or fail after 5 seconds.

    Race tests use it to know that every competing request has reached the lock before
    the test lets the lock go.
    """

    def wait(count: int) -> None:
        deadline = time.monotonic() + 5
        with engine.connect() as conn:
            while True:
                blocked = conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    )
                )
                # pg_stat_activity is a snapshot per transaction; end it to see new data.
                conn.rollback()
                if blocked >= count:
                    return
                if time.monotonic() > deadline:
                    raise AssertionError(f"only {blocked} of {count} sessions blocked on a lock")
                time.sleep(0.01)

    return wait
