"""Cart operations. Each function is one transaction on the session it is given.

Every change to a cart's items first locks the cart row (SELECT ... FOR UPDATE). Edits to
one cart therefore run one at a time, and an edit cannot slip in while checkout (which
takes the same lock) is turning the cart into an order.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.errors import DomainError, ErrorCode
from app.domain.pricing import line_total_cents, order_totals
from app.models import Cart, CartItem, CartStatus, Order, Product
from app.schemas import CartLine, CartView


def create_cart(session: Session) -> CartView:
    with session.begin():
        cart = Cart(id=uuid.uuid4(), status=CartStatus.OPEN)
        session.add(cart)
        return CartView(id=cart.id, status=cart.status, items=[], subtotal_cents=0)


def get_cart(session: Session, cart_id: uuid.UUID) -> CartView:
    with session.begin():
        cart = session.get(Cart, cart_id)
        if cart is None:
            raise _cart_not_found(cart_id)
        return _view(session, cart)


def set_item(session: Session, cart_id: uuid.UUID, product_id: int, quantity: int) -> CartView:
    """Set the exact quantity of a product in the cart. Repeating the call changes nothing."""
    with session.begin():
        cart = _lock_open_cart(session, cart_id)
        product = session.get(Product, product_id)
        if product is None:
            raise DomainError(
                ErrorCode.PRODUCT_NOT_FOUND,
                f"Product {product_id} does not exist.",
                {"product_id": product_id},
            )
        # A first check, without a lock, so the client hears early. Stock is not reserved:
        # checkout checks it again under a lock.
        if quantity > product.stock:
            raise insufficient_stock([(product, quantity)])
        item = session.get(CartItem, (cart_id, product_id))
        if item is None:
            session.add(CartItem(cart_id=cart_id, product_id=product_id, quantity=quantity))
        else:
            item.quantity = quantity
        session.flush()
        return _view(session, cart)


def remove_item(session: Session, cart_id: uuid.UUID, product_id: int) -> CartView:
    """Remove a product from the cart. Removing one that is not there is not an error."""
    with session.begin():
        cart = _lock_open_cart(session, cart_id)
        item = session.get(CartItem, (cart_id, product_id))
        if item is not None:
            session.delete(item)
            session.flush()
        return _view(session, cart)


def _lock_open_cart(session: Session, cart_id: uuid.UUID) -> Cart:
    cart = session.scalar(select(Cart).where(Cart.id == cart_id).with_for_update())
    if cart is None:
        raise _cart_not_found(cart_id)
    if cart.status is CartStatus.CHECKED_OUT:
        order_id = session.scalar(select(Order.id).where(Order.cart_id == cart_id))
        raise cart_already_checked_out(cart_id, order_id)
    return cart


def _cart_not_found(cart_id: uuid.UUID) -> DomainError:
    return DomainError(
        ErrorCode.CART_NOT_FOUND, f"Cart {cart_id} does not exist.", {"cart_id": cart_id}
    )


def cart_already_checked_out(cart_id: uuid.UUID, order_id: uuid.UUID | None) -> DomainError:
    return DomainError(
        ErrorCode.CART_ALREADY_CHECKED_OUT,
        f"Cart {cart_id} is already checked out as order {order_id}.",
        {"cart_id": cart_id, "order_id": order_id},
    )


def insufficient_stock(short: list[tuple[Product, int]]) -> DomainError:
    """One error for every line whose requested quantity is more than the stock."""
    items = [
        {"product_id": product.id, "requested": quantity, "available": product.stock}
        for product, quantity in short
    ]
    names = ", ".join(f"product {item['product_id']}" for item in items)
    return DomainError(
        ErrorCode.INSUFFICIENT_STOCK, f"Not enough stock for {names}.", {"items": items}
    )


def _view(session: Session, cart: Cart) -> CartView:
    """The cart's lines at current prices, with the subtotal."""
    rows = session.execute(
        select(CartItem.quantity, Product)
        .join(Product, CartItem.product_id == Product.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(Product.id)
    )
    lines = [
        CartLine(
            product_id=product.id,
            name=product.name,
            unit_price_cents=product.unit_price_cents,
            quantity=quantity,
            line_total_cents=line_total_cents(product.unit_price_cents, quantity),
            available_stock=product.stock,
        )
        for quantity, product in rows
    ]
    totals = order_totals(line.line_total_cents for line in lines)
    return CartView(
        id=cart.id, status=cart.status, items=lines, subtotal_cents=totals.subtotal_cents
    )
