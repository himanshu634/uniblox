"""Shopper endpoints. Each route translates HTTP to one service call and back."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, Response, status

from app.db import SessionDep
from app.domain.errors import ErrorCode
from app.schemas import (
    CartView,
    CheckoutRequest,
    OrderView,
    ProductOut,
    SetItemRequest,
    error_responses,
)
from app.services import carts, catalog, checkout, orders

router = APIRouter(tags=["shop"])

# Product ids are BIGINT. A larger number could never match, so it is refused as invalid.
ProductId = Annotated[int, Path(ge=1, le=2**63 - 1)]


@router.get("/products")
def list_products(session: SessionDep) -> list[ProductOut]:
    """All products with their current price and stock."""
    return catalog.list_products(session)


@router.post("/carts", status_code=status.HTTP_201_CREATED)
def create_cart(session: SessionDep) -> CartView:
    """Create an empty cart. Keep its id: holding the id is what gives access to the cart."""
    return carts.create_cart(session)


@router.get(
    "/carts/{cart_id}",
    responses=error_responses(ErrorCode.VALIDATION_ERROR, ErrorCode.CART_NOT_FOUND),
)
def get_cart(cart_id: uuid.UUID, session: SessionDep) -> CartView:
    """The cart's lines at current prices, with the subtotal."""
    return carts.get_cart(session, cart_id)


@router.put(
    "/carts/{cart_id}/items/{product_id}",
    responses=error_responses(
        ErrorCode.VALIDATION_ERROR,
        ErrorCode.CART_NOT_FOUND,
        ErrorCode.PRODUCT_NOT_FOUND,
        ErrorCode.CART_ALREADY_CHECKED_OUT,
        ErrorCode.INSUFFICIENT_STOCK,
    ),
)
def set_item(
    cart_id: uuid.UUID, product_id: ProductId, body: SetItemRequest, session: SessionDep
) -> CartView:
    """Set the exact quantity of a product in the cart. Sending the same request again
    gives the same cart. Stock is checked, but not reserved until checkout."""
    return carts.set_item(session, cart_id, product_id, body.quantity)


@router.delete(
    "/carts/{cart_id}/items/{product_id}",
    responses=error_responses(
        ErrorCode.VALIDATION_ERROR, ErrorCode.CART_NOT_FOUND, ErrorCode.CART_ALREADY_CHECKED_OUT
    ),
)
def remove_item(cart_id: uuid.UUID, product_id: ProductId, session: SessionDep) -> CartView:
    """Remove a product from the cart. Removing a product that is not in the cart succeeds,
    so a retried request does not fail."""
    return carts.remove_item(session, cart_id, product_id)


@router.post(
    "/carts/{cart_id}/checkout",
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": OrderView, "description": "A repeat of a checkout that already succeeded"},
        **error_responses(
            ErrorCode.VALIDATION_ERROR,
            ErrorCode.CART_NOT_FOUND,
            ErrorCode.CART_ALREADY_CHECKED_OUT,
            ErrorCode.CART_EMPTY,
            ErrorCode.INSUFFICIENT_STOCK,
            ErrorCode.PRICE_CHANGED,
            ErrorCode.COUPON_NOT_FOUND,
            ErrorCode.COUPON_ALREADY_REDEEMED,
        ),
    },
)
def checkout_cart(
    cart_id: uuid.UUID,
    response: Response,
    session: SessionDep,
    body: CheckoutRequest | None = None,
) -> OrderView:
    """Turn the cart into an order, with an optional coupon. 201 with the new order.

    Safe to retry: repeating a checkout that succeeded (same coupon, or none on both)
    returns the same order with 200, and takes no more stock."""
    body = body or CheckoutRequest()
    order, created = checkout.checkout(
        session, cart_id, body.coupon_code, body.expected_subtotal_cents
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return order


@router.get(
    "/orders/{order_id}",
    responses=error_responses(ErrorCode.VALIDATION_ERROR, ErrorCode.ORDER_NOT_FOUND),
)
def get_order(order_id: uuid.UUID, session: SessionDep) -> OrderView:
    """An order with the lines and prices copied at checkout, and how its total was reached."""
    return orders.get_order(session, order_id)
