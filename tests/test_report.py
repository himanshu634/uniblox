"""The admin report: it adds up with what the API returns, and it never writes."""

from collections import Counter

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.main import app
from app.models import Cart, Coupon, Order, OrderItem, Product
from app.services import checkout, reports


def test_report_with_no_orders_is_all_zero(client, make_product):
    product = make_product(name="Mug")

    assert client.get("/admin/report").json() == {
        "orders_placed": 0,
        "gross_revenue_cents": 0,
        "discounts_cents": 0,
        "net_revenue_cents": 0,
        "products": [
            {"product_id": product.id, "name": "Mug", "quantity_sold": 0, "revenue_cents": 0}
        ],
        "coupons": {"generated": 0, "available": 0, "redeemed": 0},
    }


def test_report_reconciles_with_the_orders_and_coupons_the_api_returns(
    client, make_product, coupon_config, place_order
):
    coupon_config(every_n=2, percent_x=10)
    mug = make_product(name="Mug", unit_price_cents=1000, stock=50)
    lamp = make_product(name="Lamp", unit_price_cents=2599, stock=50)
    unsold = make_product(name="Unsold", stock=50)
    order_ids = [place_order(mug, 2)["id"], place_order(lamp, 1)["id"]]
    code = client.post("/admin/coupons", json={"milestone_order_count": 2}).json()["code"]
    order_ids.append(place_order(lamp, 3, coupon_code=code)["id"])  # 7797, 10% = 779 off
    order_ids.append(place_order(mug, 1)["id"])
    client.post("/admin/coupons", json={"milestone_order_count": 4})  # Not used.

    report = client.get("/admin/report").json()

    orders = [client.get(f"/orders/{order_id}").json() for order_id in order_ids]
    coupons = client.get("/admin/coupons").json()

    assert report["orders_placed"] == len(orders)
    assert report["gross_revenue_cents"] == sum(o["subtotal_cents"] for o in orders)
    assert report["discounts_cents"] == sum(o["discount_cents"] for o in orders) == 779
    assert report["net_revenue_cents"] == sum(o["total_cents"] for o in orders)
    assert report["net_revenue_cents"] == report["gross_revenue_cents"] - report["discounts_cents"]

    sold = Counter()
    for order in orders:
        for line in order["items"]:
            sold[line["product_id"]] += line["quantity"]
    assert {p["product_id"]: p["quantity_sold"] for p in report["products"]} == {
        mug.id: sold[mug.id],
        lamp.id: sold[lamp.id],
        unsold.id: 0,
    }
    assert sum(p["revenue_cents"] for p in report["products"]) == report["gross_revenue_cents"]

    statuses = Counter(c["status"] for c in coupons)
    assert report["coupons"] == {
        "generated": len(coupons),
        "available": statuses["AVAILABLE"],
        "redeemed": statuses["REDEEMED"],
    }
    assert report["coupons"]["redeemed"] == sum(o["coupon_code"] is not None for o in orders)


def test_report_changes_nothing(client, db: Session, make_product, coupon_config, place_order):
    coupon_config(every_n=1)
    place_order(make_product(stock=50))
    client.post("/admin/coupons", json={"milestone_order_count": 1})

    def state():
        db.expire_all()
        counts = [
            db.scalar(select(func.count()).select_from(model))
            for model in (Product, Cart, Order, OrderItem, Coupon)
        ]
        return (
            counts,
            db.scalars(select(Product.updated_at)).all(),
            db.scalars(select(Coupon.redeemed_at)).all(),
        )

    before = state()
    first = client.get("/admin/report")
    second = client.get("/admin/report")

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert state() == before


def test_report_transaction_refuses_writes(client, make_product, monkeypatch):
    """The report runs READ ONLY, so a write slipped into it fails instead of changing data."""
    product = make_product(stock=5)
    order_totals = reports._order_totals

    def order_totals_then_a_write(session):
        session.execute(update(Product).values(stock=0))
        return order_totals(session)

    monkeypatch.setattr(reports, "_order_totals", order_totals_then_a_write)
    response = TestClient(app, raise_server_exceptions=False).get("/admin/report")

    assert response.status_code == 500
    assert client.get("/products").json()[0]["stock"] == product.stock


def test_report_reads_one_snapshot_while_an_order_commits(
    client, engine, make_product, place_order, monkeypatch
):
    """A checkout commits after the report's first query and before its second.

    The report runs at REPEATABLE READ, so every query sees the snapshot taken by the first:
    the new order is in neither the totals nor the per-product sales, and the two add up.
    At read committed, the per-product query would see the new order and they would not.
    """
    product = make_product(unit_price_cents=1000, stock=50)
    place_order(product, 1)
    cart_id = client.post("/carts").json()["id"]
    client.put(f"/carts/{cart_id}/items/{product.id}", json={"quantity": 2})
    order_totals = reports._order_totals

    def order_totals_then_a_checkout_commits(session):
        totals = order_totals(session)
        with Session(engine) as other:
            checkout.checkout(other, cart_id)
        return totals

    monkeypatch.setattr(reports, "_order_totals", order_totals_then_a_checkout_commits)
    report = client.get("/admin/report").json()

    assert report["orders_placed"] == 1
    assert report["gross_revenue_cents"] == 1000
    assert [p["quantity_sold"] for p in report["products"]] == [1]
    assert sum(p["revenue_cents"] for p in report["products"]) == report["gross_revenue_cents"]
    # The order did commit: the next report counts it.
    monkeypatch.undo()
    assert client.get("/admin/report").json()["orders_placed"] == 2
