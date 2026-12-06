"""The database constraints are the last line of defence for the invariants.

Each test writes a row that the service code must never write, and checks that Postgres
refuses it. If a service bug slips through, the commit fails instead of corrupting data.
"""

import uuid

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Cart, CartStatus, Coupon, Order, OrderItem, Product


def make_order(cart: Cart, **fields) -> Order:
    values = {"subtotal_cents": 1000, "discount_cents": 0, "total_cents": 1000} | fields
    return Order(id=uuid.uuid4(), cart_id=cart.id, **values)


def test_stock_cannot_go_below_zero(db: Session):
    product = Product(name="Limited lamp", unit_price_cents=2500, stock=1)
    db.add(product)
    db.commit()

    with pytest.raises(IntegrityError, match="ck_products_stock_not_negative"):
        db.execute(update(Product).values(stock=Product.stock - 2))
    db.rollback()

    assert db.get(Product, product.id).stock == 1


def test_cart_becomes_at_most_one_order(db: Session):
    cart = Cart(id=uuid.uuid4(), status=CartStatus.CHECKED_OUT)
    db.add(cart)
    db.add(make_order(cart))
    db.commit()

    db.add(make_order(cart))
    with pytest.raises(IntegrityError, match="uq_orders_cart_id"):
        db.commit()


def test_coupon_is_redeemed_by_at_most_one_order(db: Session):
    coupon = Coupon(code="SAVE10", milestone_order_count=5, percent_off=10)
    first_cart, second_cart = Cart(id=uuid.uuid4()), Cart(id=uuid.uuid4())
    db.add_all([coupon, first_cart, second_cart])
    with_coupon = {
        "coupon_code": "SAVE10",
        "discount_percent": 10,
        "discount_cents": 100,
        "total_cents": 900,
    }
    db.add(make_order(first_cart, **with_coupon))
    db.commit()

    db.add(make_order(second_cart, **with_coupon))
    with pytest.raises(IntegrityError, match="uq_orders_coupon_code"):
        db.commit()


def test_one_coupon_per_milestone(db: Session):
    db.add(Coupon(code="FIRST", milestone_order_count=5, percent_off=10))
    db.commit()

    db.add(Coupon(code="SECOND", milestone_order_count=5, percent_off=10))
    with pytest.raises(IntegrityError, match="uq_coupons_milestone_order_count"):
        db.commit()


@pytest.mark.parametrize(
    ("fields", "constraint"),
    [
        ({"total_cents": 999}, "ck_orders_total_matches"),
        (
            {"coupon_code": "SAVE10", "discount_percent": 10, "discount_cents": 1500},
            "ck_orders_discount_range",
        ),
        ({"discount_cents": 100, "total_cents": 900}, "ck_orders_coupon_fields_match"),
    ],
    ids=["total_not_subtotal_minus_discount", "discount_above_subtotal", "discount_without_coupon"],
)
def test_order_totals_must_add_up(db: Session, fields: dict, constraint: str):
    cart = Cart(id=uuid.uuid4())
    db.add_all([cart, Coupon(code="SAVE10", milestone_order_count=5, percent_off=10)])
    db.flush()
    # Keep total = subtotal - discount true, so only the constraint under test can fail.
    values = {"total_cents": 1000 - fields.get("discount_cents", 0)} | fields
    db.add(make_order(cart, **values))
    with pytest.raises(IntegrityError, match=constraint):
        db.commit()


def test_order_line_total_must_equal_price_times_quantity(db: Session):
    product = Product(name="Mug", unit_price_cents=1000, stock=5)
    cart = Cart(id=uuid.uuid4())
    db.add_all([product, cart])
    db.flush()
    order = make_order(cart)
    order.items.append(
        OrderItem(
            product_id=product.id,
            product_name="Mug",
            unit_price_cents=1000,
            quantity=2,
            line_total_cents=1999,
        )
    )
    db.add(order)
    with pytest.raises(IntegrityError, match="ck_order_items_line_total_matches"):
        db.commit()
