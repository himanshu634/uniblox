"""Shopper endpoints. Each route translates HTTP to one service call and back."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, status

from app.db import SessionDep
from app.domain.errors import ErrorCode
from app.schemas import CartView, ProductOut, SetItemRequest, error_responses
from app.services import carts, catalog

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
