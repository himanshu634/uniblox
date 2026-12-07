import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.pricing import order_totals
from app.main import app
from app.models import Cart, CartStatus, Coupon, Order, Product
from app.services import checkout as checkout_service


def new_cart(client: TestClient, *lines: tuple[Product, int]) -> str:
    cart_id = client.post("/carts").json()["id"]
    for product, quantity in lines:
        response = client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": quantity})
        assert response.status_code == 200
    return cart_id


def make_coupon(db: Session, code: str = "SAVE10", percent_off: int = 10) -> str:
    milestone = (db.scalar(select(func.count()).select_from(Coupon)) + 1) * 5
    db.add(Coupon(code=code, milestone_order_count=milestone, percent_off=percent_off))
    db.commit()
    return code


def error(response) -> dict:
    return response.json()["error"]


def stock(db: Session, product: Product) -> int:
    db.expire_all()
    return db.get(Product, product.id).stock


def order_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Order))


def coupon_redeemed(db: Session, code: str) -> bool:
    db.expire_all()
    return db.get(Coupon, code).redeemed_at is not None


def cart_status(client: TestClient, cart_id: str) -> str:
    return client.get(f"/carts/{cart_id}").json()["status"]


# --- Placing an order ---------------------------------------------------------------------


def test_checkout_places_an_order_and_takes_the_stock(client, db, make_product):
    shirt = make_product(name="Shirt", unit_price_cents=1999, stock=10)
    mug = make_product(name="Mug", unit_price_cents=1000, stock=5)
    cart_id = new_cart(client, (shirt, 2), (mug, 1))

    response = client.post(f"/carts/{cart_id}/checkout")

    assert response.status_code == 201
    order = response.json()
    assert order["cart_id"] == cart_id
    assert order["items"] == [
        {
            "product_id": shirt.id,
            "product_name": "Shirt",
            "unit_price_cents": 1999,
            "quantity": 2,
            "line_total_cents": 3998,
        },
        {
            "product_id": mug.id,
            "product_name": "Mug",
            "unit_price_cents": 1000,
            "quantity": 1,
            "line_total_cents": 1000,
        },
    ]
    assert order["subtotal_cents"] == 4998
    assert order["coupon_code"] is None
    assert order["discount_percent"] is None
    assert order["discount_cents"] == 0
    assert order["total_cents"] == 4998
    assert (stock(db, shirt), stock(db, mug)) == (8, 4)
    assert cart_status(client, cart_id) == "CHECKED_OUT"
    assert client.get(f"/orders/{order['id']}").json() == order


def test_checkout_without_a_body_works(client, make_product):
    cart_id = new_cart(client, (make_product(), 1))

    assert client.post(f"/carts/{cart_id}/checkout").status_code == 201


def test_coupon_discount_rounds_down_and_redeems_the_coupon(client, db, make_product):
    product = make_product(unit_price_cents=1999)
    code = make_coupon(db, "SAVE10", percent_off=10)
    cart_id = new_cart(client, (product, 1))

    # Codes are matched case-insensitively, and surrounding spaces are ignored.
    response = client.post(f"/carts/{cart_id}/checkout", json={"coupon_code": " save10 "})

    assert response.status_code == 201
    order = response.json()
    # 10% of 1999 is 199.9; the discount rounds down to 199.
    assert (order["coupon_code"], order["discount_percent"]) == (code, 10)
    assert (order["subtotal_cents"], order["discount_cents"], order["total_cents"]) == (
        1999,
        199,
        1800,
    )
    assert coupon_redeemed(db, code)


def test_order_keeps_its_prices_after_the_product_changes(client, db, make_product):
    product = make_product(name="Mug", unit_price_cents=1000)
    cart_id = new_cart(client, (product, 2))
    order = client.post(f"/carts/{cart_id}/checkout").json()

    db.execute(
        update(Product)
        .where(Product.id == product.id)
        .values(name="Renamed mug", unit_price_cents=5000)
    )
    db.commit()

    assert client.get(f"/orders/{order['id']}").json() == order


def test_unknown_order_is_404(client):
    missing = "00000000-0000-4000-8000-000000000000"

    response = client.get(f"/orders/{missing}")

    assert response.status_code == 404
    assert error(response) == {
        "code": "ORDER_NOT_FOUND",
        "message": f"Order {missing} does not exist.",
        "details": {"order_id": missing},
    }


# --- Retries ------------------------------------------------------------------------------


def test_repeated_checkout_returns_the_same_order_and_takes_stock_once(client, db, make_product):
    product = make_product(stock=5)
    code = make_coupon(db)
    cart_id = new_cart(client, (product, 2))
    url = f"/carts/{cart_id}/checkout"

    first = client.post(url, json={"coupon_code": code})
    repeat = client.post(url, json={"coupon_code": code.lower()})

    assert (first.status_code, repeat.status_code) == (201, 200)
    assert repeat.json() == first.json()
    assert stock(db, product) == 3
    assert order_count(db) == 1


def test_checkout_of_a_used_cart_with_a_different_coupon_is_409(client, db, make_product):
    product = make_product(stock=5)
    code = make_coupon(db)
    cart_id = new_cart(client, (product, 1))
    url = f"/carts/{cart_id}/checkout"
    order = client.post(url).json()

    response = client.post(url, json={"coupon_code": code})

    assert response.status_code == 409
    assert error(response)["code"] == "CART_ALREADY_CHECKED_OUT"
    assert error(response)["details"] == {"cart_id": cart_id, "order_id": order["id"]}
    assert not coupon_redeemed(db, code)
    assert stock(db, product) == 4


# --- Failures change nothing --------------------------------------------------------------


def test_unknown_cart_is_404(client):
    missing = "00000000-0000-4000-8000-000000000000"

    response = client.post(f"/carts/{missing}/checkout")

    assert response.status_code == 404
    assert error(response)["code"] == "CART_NOT_FOUND"


def test_empty_cart_is_422(client, db):
    cart_id = new_cart(client)

    response = client.post(f"/carts/{cart_id}/checkout")

    assert response.status_code == 422
    assert error(response)["code"] == "CART_EMPTY"
    assert cart_status(client, cart_id) == "OPEN"
    assert order_count(db) == 0


def test_every_short_line_is_listed_and_nothing_changes(client, db, make_product):
    a = make_product(stock=5)
    b = make_product(stock=5)
    c = make_product(stock=5)
    code = make_coupon(db)
    cart_id = new_cart(client, (a, 3), (b, 1), (c, 4))
    # Stock falls after the items were added. Adding an item checks stock; it does not
    # reserve it.
    db.execute(update(Product).where(Product.id.in_([a.id, c.id])).values(stock=2))
    db.commit()

    response = client.post(f"/carts/{cart_id}/checkout", json={"coupon_code": code})

    assert response.status_code == 409
    assert error(response)["code"] == "INSUFFICIENT_STOCK"
    assert error(response)["details"] == {
        "items": [
            {"product_id": a.id, "requested": 3, "available": 2},
            {"product_id": c.id, "requested": 4, "available": 2},
        ]
    }
    assert [stock(db, p) for p in (a, b, c)] == [2, 5, 2]
    assert not coupon_redeemed(db, code)
    assert cart_status(client, cart_id) == "OPEN"
    assert order_count(db) == 0


def test_changed_price_is_409_when_the_client_sends_its_subtotal(client, db, make_product):
    product = make_product(unit_price_cents=1000, stock=5)
    cart_id = new_cart(client, (product, 2))
    db.execute(update(Product).where(Product.id == product.id).values(unit_price_cents=1100))
    db.commit()
    url = f"/carts/{cart_id}/checkout"

    response = client.post(url, json={"expected_subtotal_cents": 2000})

    assert response.status_code == 409
    assert error(response)["code"] == "PRICE_CHANGED"
    assert error(response)["details"] == {
        "expected_subtotal_cents": 2000,
        "actual_subtotal_cents": 2200,
    }
    assert stock(db, product) == 5
    assert order_count(db) == 0
    # With the new subtotal, the same cart checks out.
    assert client.post(url, json={"expected_subtotal_cents": 2200}).status_code == 201


def test_unknown_coupon_is_422_and_nothing_changes(client, db, make_product):
    product = make_product(stock=5)
    cart_id = new_cart(client, (product, 1))

    response = client.post(f"/carts/{cart_id}/checkout", json={"coupon_code": "nope"})

    assert response.status_code == 422
    assert error(response)["code"] == "COUPON_NOT_FOUND"
    assert error(response)["details"] == {"coupon_code": "NOPE"}
    assert stock(db, product) == 5
    assert cart_status(client, cart_id) == "OPEN"


def test_used_coupon_is_409_and_nothing_changes(client, db, make_product):
    product = make_product(stock=5)
    code = make_coupon(db)
    first = new_cart(client, (product, 1))
    second = new_cart(client, (product, 1))
    assert client.post(f"/carts/{first}/checkout", json={"coupon_code": code}).status_code == 201

    response = client.post(f"/carts/{second}/checkout", json={"coupon_code": code})

    assert response.status_code == 409
    assert error(response)["code"] == "COUPON_ALREADY_REDEEMED"
    assert error(response)["details"] == {"coupon_code": code}
    assert stock(db, product) == 4
    assert cart_status(client, second) == "OPEN"


@pytest.mark.parametrize(
    "body",
    [
        {"expected_subtotal_cents": "100"},
        {"expected_subtotal_cents": 1.5},
        {"expected_subtotal_cents": -1},
        {"expected_subtotal_cents": True},
        {"coupon_code": ""},
        {"coupon_code": "   "},
        {"coupon_code": 10},
        {"coupon_code": "X" * 65},
    ],
)
def test_invalid_checkout_body_is_422(client, db, make_product, body):
    cart_id = new_cart(client, (make_product(), 1))

    response = client.post(f"/carts/{cart_id}/checkout", json=body)

    assert response.status_code == 422
    assert error(response)["code"] == "VALIDATION_ERROR"
    assert order_count(db) == 0


def test_a_failure_after_the_coupon_is_redeemed_rolls_everything_back(
    client, db, make_product, monkeypatch
):
    """The order, stock, cart and coupon are written in one transaction.

    A stock or price failure happens before the coupon is touched, so it cannot show this.
    Here the checkout does all of its writes and then fails, as a crash before commit would.
    """
    product = make_product(stock=5)
    code = make_coupon(db)
    cart_id = new_cart(client, (product, 2))
    place_order = checkout_service._place_order

    def place_order_then_fail(*args, **kwargs):
        place_order(*args, **kwargs)
        raise RuntimeError("crash after every write, before commit")

    monkeypatch.setattr(checkout_service, "_place_order", place_order_then_fail)
    response = TestClient(app, raise_server_exceptions=False).post(
        f"/carts/{cart_id}/checkout", json={"coupon_code": code}
    )

    assert response.status_code == 500
    assert stock(db, product) == 5
    assert not coupon_redeemed(db, code)
    assert cart_status(client, cart_id) == "OPEN"
    assert order_count(db) == 0
    # The coupon is still usable.
    monkeypatch.undo()
    assert client.post(f"/carts/{cart_id}/checkout", json={"coupon_code": code}).status_code == 201


def test_stock_write_is_relative_so_a_stale_read_cannot_oversell(client, db, engine, make_product):
    """The database backstop under the product lock, tested without the lock.

    A checkout reads stock 1 with no lock, another sale takes that unit and commits, then
    the checkout writes its order. A relative write (stock - 1) gives -1, which
    CHECK stock >= 0 refuses. An absolute write of the number read earlier (1 - 1 = 0) would
    be accepted, and the last unit would be sold twice.
    """
    product = make_product(stock=1)
    product_id = product.id
    cart_id = uuid.UUID(new_cart(client, (product, 1)))

    with Session(engine) as checkout_session:
        stale = checkout_session.get(Product, product_id)  # Reads stock 1, with no lock.
        cart = checkout_session.get(Cart, cart_id)
        db.execute(update(Product).where(Product.id == product_id).values(stock=0))
        db.commit()  # Another sale took the last unit.

        with pytest.raises(IntegrityError, match="ck_products_stock_not_negative"):
            checkout_service._place_order(
                checkout_session, cart, [stale], {product_id: 1}, None, order_totals([1000])
            )

    assert stock(db, product) == 0
    assert order_count(db) == 0


# --- Races --------------------------------------------------------------------------------
#
# Each test holds the contested lock on `db`, lets every request queue behind it, then lets
# go (the `race` fixture), so the requests really overlap. Each one fails if its lock or
# guard is removed from app/services/checkout.py.


def test_concurrent_checkouts_never_oversell(client, db, make_product, race):
    product = make_product(stock=1)
    carts = [new_cart(client, (product, 1)) for _ in range(5)]

    db.execute(select(Product).where(Product.id == product.id).with_for_update())
    responses = race([("POST", f"/carts/{c}/checkout", None) for c in carts])

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [201, 409, 409, 409, 409]
    assert {error(r)["code"] for r in responses if r.status_code == 409} == {"INSUFFICIENT_STOCK"}
    assert stock(db, product) == 0
    assert order_count(db) == 1


def test_concurrent_retries_of_one_cart_make_one_order(client, db, make_product, race):
    product = make_product(stock=10)
    cart_id = new_cart(client, (product, 2))
    url = f"/carts/{cart_id}/checkout"

    db.execute(select(Cart).where(Cart.id == cart_id).with_for_update())
    responses = race([("POST", url, None)] * 5)

    assert sorted(r.status_code for r in responses) == [200, 200, 200, 200, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert stock(db, product) == 8
    assert order_count(db) == 1


def test_concurrent_checkouts_redeem_a_coupon_once(client, db, make_product, race):
    first_product = make_product(stock=5)
    second_product = make_product(stock=5)
    code = make_coupon(db)
    first = new_cart(client, (first_product, 1))
    second = new_cart(client, (second_product, 1))
    body = {"coupon_code": code}

    db.execute(select(Coupon).where(Coupon.code == code).with_for_update())
    responses = race(
        [("POST", f"/carts/{first}/checkout", body), ("POST", f"/carts/{second}/checkout", body)]
    )

    assert sorted(r.status_code for r in responses) == [201, 409]
    loser = next(r for r in responses if r.status_code == 409)
    assert error(loser)["code"] == "COUPON_ALREADY_REDEEMED"
    assert order_count(db) == 1
    db.expire_all()
    winner_cart = db.scalars(select(Order.cart_id)).one()
    loser_cart, loser_product = (
        (second, second_product) if str(winner_cart) == first else (first, first_product)
    )
    assert db.get(Cart, loser_cart).status is CartStatus.OPEN
    assert stock(db, loser_product) == 5
