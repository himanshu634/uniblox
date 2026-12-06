from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.main import app
from app.models import Cart, CartItem, CartStatus, Product


def new_cart(client: TestClient) -> str:
    response = client.post("/carts")
    assert response.status_code == 201
    return response.json()["id"]


def error_code(response) -> str:
    return response.json()["error"]["code"]


def test_products_are_listed_with_price_and_stock(client, make_product):
    make_product(name="Mug", unit_price_cents=1000, stock=3)
    make_product(name="Pen", unit_price_cents=150, stock=0)

    response = client.get("/products")

    assert response.status_code == 200
    assert response.json() == [
        {"id": 1, "name": "Mug", "unit_price_cents": 1000, "stock": 3},
        {"id": 2, "name": "Pen", "unit_price_cents": 150, "stock": 0},
    ]


def test_new_cart_is_open_and_empty(client):
    cart_id = new_cart(client)

    response = client.get(f"/carts/{cart_id}")

    assert response.status_code == 200
    assert response.json() == {"id": cart_id, "status": "OPEN", "items": [], "subtotal_cents": 0}


def test_cart_shows_line_totals_and_subtotal(client, make_product):
    shirt = make_product(name="Shirt", unit_price_cents=1999, stock=10)
    jeans = make_product(name="Jeans", unit_price_cents=4999, stock=10)
    cart_id = new_cart(client)

    client.put(f"/carts/{cart_id}/items/{shirt.id}", json={"quantity": 3})
    response = client.put(f"/carts/{cart_id}/items/{jeans.id}", json={"quantity": 1})

    assert response.status_code == 200
    cart = response.json()
    assert [(line["name"], line["line_total_cents"]) for line in cart["items"]] == [
        ("Shirt", 5997),
        ("Jeans", 4999),
    ]
    assert cart["subtotal_cents"] == 10996


def test_set_item_sets_the_quantity_and_is_safe_to_repeat(client, make_product):
    product = make_product(stock=10)
    cart_id = new_cart(client)
    url = f"/carts/{cart_id}/items/{product.id}"

    first = client.put(url, json={"quantity": 2})
    repeat = client.put(url, json={"quantity": 2})
    changed = client.put(url, json={"quantity": 5})

    assert first.json() == repeat.json()
    assert [line["quantity"] for line in repeat.json()["items"]] == [2]
    assert [line["quantity"] for line in changed.json()["items"]] == [5]


@pytest.mark.parametrize(
    "body",
    [
        {"quantity": 0},
        {"quantity": -1},
        {"quantity": 1.5},
        {"quantity": "2"},
        {"quantity": True},
        {"quantity": None},
        {},
    ],
    ids=["zero", "negative", "fraction", "string", "bool", "null", "missing"],
)
def test_invalid_quantity_is_refused_and_cart_unchanged(client, make_product, body):
    product = make_product(stock=10)
    cart_id = new_cart(client)

    response = client.put(f"/carts/{cart_id}/items/{product.id}", json=body)

    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_unknown_cart_is_404_for_every_cart_route(client, make_product):
    product = make_product()
    missing = "00000000-0000-4000-8000-000000000000"

    for response in [
        client.get(f"/carts/{missing}"),
        client.put(f"/carts/{missing}/items/{product.id}", json={"quantity": 1}),
        client.delete(f"/carts/{missing}/items/{product.id}"),
    ]:
        assert response.status_code == 404
        assert error_code(response) == "CART_NOT_FOUND"


def test_unknown_product_is_404_and_cart_unchanged(client):
    cart_id = new_cart(client)

    response = client.put(f"/carts/{cart_id}/items/999", json={"quantity": 1})

    assert response.status_code == 404
    assert response.json()["error"] == {
        "code": "PRODUCT_NOT_FOUND",
        "message": "Product 999 does not exist.",
        "details": {"product_id": 999},
    }
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_product_id_beyond_bigint_is_a_validation_error_not_a_crash(client):
    cart_id = new_cart(client)

    response = client.put(f"/carts/{cart_id}/items/{2**63}", json={"quantity": 1})

    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"


def test_quantity_above_stock_is_409_with_both_numbers(client, make_product):
    product = make_product(stock=2)
    cart_id = new_cart(client)

    response = client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": 3})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    # The same shape as checkout's, which can list several lines.
    assert response.json()["error"]["details"] == {
        "items": [{"product_id": product.id, "requested": 3, "available": 2}]
    }
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_remove_item_is_safe_to_repeat(client, make_product):
    product = make_product()
    cart_id = new_cart(client)
    url = f"/carts/{cart_id}/items/{product.id}"
    client.put(url, json={"quantity": 1})

    first = client.delete(url)
    repeat = client.delete(url)

    assert first.status_code == repeat.status_code == 200
    assert first.json()["items"] == repeat.json()["items"] == []


def test_cart_shows_the_current_price(client, db: Session, make_product):
    product = make_product(unit_price_cents=1000)
    cart_id = new_cart(client)
    client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": 2})

    db.execute(update(Product).where(Product.id == product.id).values(unit_price_cents=1200))
    db.commit()

    cart = client.get(f"/carts/{cart_id}").json()
    assert cart["items"][0]["unit_price_cents"] == 1200
    assert cart["subtotal_cents"] == 2400


def test_checked_out_cart_cannot_change(client, db: Session, make_product):
    product = make_product()
    cart_id = new_cart(client)
    url = f"/carts/{cart_id}/items/{product.id}"
    client.put(url, json={"quantity": 1})
    # Checkout does not exist yet, so mark the cart directly.
    db.execute(update(Cart).where(Cart.id == cart_id).values(status=CartStatus.CHECKED_OUT))
    db.commit()

    for response in [client.put(url, json={"quantity": 2}), client.delete(url)]:
        assert response.status_code == 409
        assert error_code(response) == "CART_ALREADY_CHECKED_OUT"
    cart = client.get(f"/carts/{cart_id}").json()
    assert cart["status"] == "CHECKED_OUT"
    assert [line["quantity"] for line in cart["items"]] == [1]


def test_concurrent_puts_of_one_new_item_all_succeed(
    client, db: Session, make_product, wait_until_blocked
):
    """Ten requests add the same new product to one cart at the same moment.

    The test holds the cart's row lock, lets all ten requests pile up behind it, then lets
    go, so the overlap is certain rather than left to timing. Each request must lock the
    cart before it reads the cart's items. Without that lock, all ten would read "not in
    the cart" and insert, and nine would fail on the primary key with a 500.
    """
    product_id = make_product(stock=100).id
    cart_id = new_cart(client)
    url = f"/carts/{cart_id}/items/{product_id}"
    requests = 10

    def put(quantity: int) -> int:
        return (
            TestClient(app, raise_server_exceptions=False)
            .put(url, json={"quantity": quantity})
            .status_code
        )

    db.execute(select(Cart).where(Cart.id == cart_id).with_for_update())
    with ThreadPoolExecutor(requests) as pool:
        results = [pool.submit(put, quantity) for quantity in range(1, requests + 1)]
        wait_until_blocked(requests)
        db.commit()  # Lets go of the cart lock.
        statuses = [result.result() for result in results]

    assert statuses == [200] * requests
    db.expire_all()
    items = db.scalars(select(CartItem)).all()
    assert len(items) == 1
    assert 1 <= items[0].quantity <= requests
