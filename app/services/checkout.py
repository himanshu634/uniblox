"""Checkout: turn an open cart into an order. See docs/LLD.md section 4.

Everything happens in one transaction, which takes three locks, always in this order:

1. The cart row. A retry of the same checkout, or an item edit, waits here.
2. The cart's product rows, in id order. Two checkouts that share products queue on the
   same first row instead of deadlocking, and the stock they read cannot change under them.
3. The coupon row, through a guarded UPDATE that only matches an unredeemed coupon.

Any error before commit rolls everything back, so a failed checkout takes no stock and
leaves its coupon available.
"""

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.domain.errors import DomainError, ErrorCode
from app.domain.pricing import Totals, line_total_cents, order_totals
from app.models import Cart, CartItem, CartStatus, Coupon, Order, OrderItem, Product
from app.schemas import OrderView
from app.services.carts import cart_already_checked_out, insufficient_stock


def checkout(
    session: Session,
    cart_id: uuid.UUID,
    coupon_code: str | None = None,
    expected_subtotal_cents: int | None = None,
) -> tuple[OrderView, bool]:
    """Place the order for a cart. Returns the order, and True if this call created it.

    A repeat of a checkout that already succeeded (same coupon, or no coupon on both)
    returns the existing order with False, so a client can retry safely.
    """
    code = coupon_code.upper() if coupon_code is not None else None
    with session.begin():
        cart = session.scalar(select(Cart).where(Cart.id == cart_id).with_for_update())
        if cart is None:
            raise DomainError(
                ErrorCode.CART_NOT_FOUND, f"Cart {cart_id} does not exist.", {"cart_id": cart_id}
            )

        if cart.status is CartStatus.CHECKED_OUT:
            order = session.scalars(select(Order).where(Order.cart_id == cart_id)).one()
            if order.coupon_code != code:
                raise cart_already_checked_out(cart_id, order.id)
            return OrderView.model_validate(order), False

        # Product ids and quantities only. Loading Product objects here would put them in
        # the session, and the locking SELECT below could then return them with stale stock.
        quantities = dict(
            session.execute(
                select(CartItem.product_id, CartItem.quantity).where(CartItem.cart_id == cart_id)
            ).all()
        )
        if not quantities:
            raise DomainError(
                ErrorCode.CART_EMPTY, "The cart has no items to check out.", {"cart_id": cart_id}
            )

        products = session.scalars(
            select(Product)
            .where(Product.id.in_(quantities))
            .order_by(Product.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()

        short = [(p, quantities[p.id]) for p in products if quantities[p.id] > p.stock]
        if short:
            raise insufficient_stock(short)

        line_totals = [line_total_cents(p.unit_price_cents, quantities[p.id]) for p in products]
        subtotal = order_totals(line_totals).subtotal_cents
        if expected_subtotal_cents is not None and expected_subtotal_cents != subtotal:
            raise DomainError(
                ErrorCode.PRICE_CHANGED,
                "The cart's subtotal has changed since the client last saw it.",
                {
                    "expected_subtotal_cents": expected_subtotal_cents,
                    "actual_subtotal_cents": subtotal,
                },
            )

        percent = _redeem_coupon(session, code) if code is not None else None
        totals = order_totals(line_totals, percent)

        order = _place_order(session, cart, products, quantities, code, totals)
        return OrderView.model_validate(order), True


def _redeem_coupon(session: Session, code: str) -> int:
    """Mark the coupon redeemed and return its percent off.

    The WHERE clause only matches an unredeemed coupon. A second checkout with the same code
    waits on the row lock that this UPDATE takes; once the first commits, Postgres checks
    the WHERE again, finds the coupon redeemed and updates nothing.
    """
    percent = session.scalar(
        update(Coupon)
        .where(Coupon.code == code, Coupon.redeemed_at.is_(None))
        .values(redeemed_at=func.now())
        .returning(Coupon.percent_off)
    )
    if percent is not None:
        return percent
    if session.get(Coupon, code) is None:
        raise DomainError(
            ErrorCode.COUPON_NOT_FOUND, f"Coupon {code} does not exist.", {"coupon_code": code}
        )
    raise DomainError(
        ErrorCode.COUPON_ALREADY_REDEEMED,
        f"Coupon {code} has already been used.",
        {"coupon_code": code},
    )


def _place_order(
    session: Session,
    cart: Cart,
    products: list[Product],
    quantities: dict[int, int],
    coupon_code: str | None,
    totals: Totals,
) -> Order:
    """Write the order with a copy of each line, take the stock and close the cart."""
    order = Order(
        id=uuid.uuid4(),
        cart_id=cart.id,
        subtotal_cents=totals.subtotal_cents,
        coupon_code=coupon_code,
        discount_percent=totals.discount_percent,
        discount_cents=totals.discount_cents,
        total_cents=totals.total_cents,
        items=[
            OrderItem(
                product_id=p.id,
                product_name=p.name,
                unit_price_cents=p.unit_price_cents,
                quantity=quantities[p.id],
                line_total_cents=line_total_cents(p.unit_price_cents, quantities[p.id]),
            )
            for p in products
        ],
    )
    session.add(order)
    for product in products:
        # Relative (stock = stock - quantity), never a number worked out from the stock read
        # above. The row lock already makes the read current; if a lock were ever lost, this
        # write would take the stock below zero and CHECK stock >= 0 would refuse it, instead
        # of quietly writing 0 and overselling.
        session.execute(
            update(Product)
            .where(Product.id == product.id)
            .values(stock=Product.stock - quantities[product.id])
        )
    cart.status = CartStatus.CHECKED_OUT
    session.flush()
    return order
