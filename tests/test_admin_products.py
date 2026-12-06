"""Administrator price and stock changes."""

import pytest
from sqlalchemy import select

from app.models import Product


def error(response) -> dict:
    return response.json()["error"]


def stock(db, product) -> int:
    db.expire_all()
    return db.get(Product, product.id).stock


def test_new_price_shows_in_carts_but_not_in_placed_orders(client, make_product, place_order):
    product = make_product(name="Mug", unit_price_cents=1000, stock=10)
    order = place_order(product, 1)
    cart_id = client.post("/carts").json()["id"]
    client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": 1})

    response = client.patch(f"/admin/products/{product.id}", json={"unit_price_cents": 1250})

    assert response.status_code == 200
    assert response.json() == {
        "id": product.id,
        "name": "Mug",
        "unit_price_cents": 1250,
        "stock": 9,
    }
    assert client.get(f"/carts/{cart_id}").json()["subtotal_cents"] == 1250
    assert client.get(f"/orders/{order['id']}").json() == order


def test_stock_changes_by_an_amount(client, make_product):
    product = make_product(stock=10)
    url = f"/admin/products/{product.id}"

    assert client.patch(url, json={"stock_change": 5}).json()["stock"] == 15
    assert client.patch(url, json={"stock_change": -15}).json()["stock"] == 0
    both = client.patch(url, json={"stock_change": 3, "unit_price_cents": 999}).json()
    assert (both["stock"], both["unit_price_cents"]) == (3, 999)


def test_stock_cannot_go_below_zero(client, db, make_product):
    product = make_product(unit_price_cents=1000, stock=2)

    response = client.patch(
        f"/admin/products/{product.id}", json={"stock_change": -3, "unit_price_cents": 500}
    )

    assert response.status_code == 409
    assert error(response)["code"] == "STOCK_WOULD_GO_NEGATIVE"
    assert error(response)["details"] == {"product_id": product.id, "stock": 2, "stock_change": -3}
    db.expire_all()
    unchanged = db.get(Product, product.id)
    assert (unchanged.stock, unchanged.unit_price_cents) == (2, 1000)


def test_unknown_product_is_404(client):
    response = client.patch("/admin/products/999", json={"stock_change": 1})

    assert response.status_code == 404
    assert error(response)["code"] == "PRODUCT_NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"stock_change": 0},
        {"stock_change": 1.5},
        {"stock_change": "5"},
        {"stock_change": True},
        {"stock_change": 2**31},
        {"unit_price_cents": 0},
        {"unit_price_cents": 2**63},
        {"unit_price_cents": None, "stock_change": None},
    ],
)
def test_invalid_change_is_422(client, make_product, body):
    product = make_product()

    response = client.patch(f"/admin/products/{product.id}", json=body)

    assert response.status_code == 422
    assert error(response)["code"] == "VALIDATION_ERROR"


def test_concurrent_restocks_all_count(client, db, make_product, race):
    """Five restocks of +1 at once raise the stock by exactly 5.

    The change is applied in the database (`stock = stock + 1`) under the row lock. If it
    were read in Python and written back, the five would each write 10 + 1.
    """
    product = make_product(stock=10)
    url = f"/admin/products/{product.id}"

    db.execute(select(Product).where(Product.id == product.id).with_for_update())
    responses = race([("PATCH", url, {"stock_change": 1})] * 5)

    assert [r.status_code for r in responses] == [200] * 5
    assert stock(db, product) == 15
