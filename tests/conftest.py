import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from httpx import Response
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


@pytest.fixture
def race(db: Session, wait_until_blocked: Callable[[int], None]) -> Callable[..., list[Response]]:
    """Send requests at once while `db` holds a lock; release it once all of them wait on it.

    The test takes the contested lock on `db` first. Each request runs in its own thread with
    its own client, so they really overlap on the server. Each request is
    (method, url, json body or None).
    """

    def run(requests: list[tuple[str, str, dict | None]]) -> list[Response]:
        def send(method: str, url: str, body: dict | None) -> Response:
            return TestClient(app, raise_server_exceptions=False).request(method, url, json=body)

        with ThreadPoolExecutor(len(requests)) as pool:
            futures = [pool.submit(send, *request) for request in requests]
            wait_until_blocked(len(requests))
            db.commit()  # Lets go of the lock.
            return [future.result() for future in futures]

    return run


@pytest.fixture
def place_order(client: TestClient, make_product: Callable[..., Product]) -> Callable[..., dict]:
    """Place an order through the API: a new cart, one product, checkout. Returns the order."""

    def place(product: Product | None = None, quantity: int = 1, coupon_code: str | None = None):
        product = product or make_product()
        cart_id = client.post("/carts").json()["id"]
        put = client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": quantity})
        assert put.status_code == 200, put.json()
        body = {"coupon_code": coupon_code} if coupon_code else None
        response = client.post(f"/carts/{cart_id}/checkout", json=body)
        assert response.status_code == 201, response.json()
        return response.json()

    return place


@pytest.fixture
def coupon_config(client: TestClient) -> Callable[..., None]:
    """Set n and x for the API, so a test needs only a few orders to reach a milestone."""

    def configure(every_n: int = 2, percent_x: int = 10) -> None:
        settings = get_settings().model_copy(
            update={"coupon_every_n": every_n, "coupon_percent_x": percent_x}
        )
        app.dependency_overrides[get_settings] = lambda: settings

    return configure
