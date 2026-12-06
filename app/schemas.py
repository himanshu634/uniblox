"""Request and response bodies of the HTTP API. Services return these models."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.errors import HTTP_STATUS, ErrorCode
from app.models import CartStatus


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """Every error response has this shape. Clients branch on `error.code`."""

    error: ErrorBody


def error_responses(*codes: ErrorCode) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` for the error codes a route can return, grouped by HTTP status.

    Listing 422 here also replaces FastAPI's default validation schema, which has a
    different shape from the one this API returns.
    """
    by_status: dict[int, list[str]] = {}
    for code in codes:
        by_status.setdefault(HTTP_STATUS[code], []).append(code.value)
    return {
        status: {"model": ErrorResponse, "description": ", ".join(names)}
        for status, names in sorted(by_status.items())
    }


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    unit_price_cents: int
    stock: int


class SetItemRequest(BaseModel):
    # Strict: true, 2.0 and "2" are refused instead of being read as a quantity.
    quantity: Annotated[int, Field(gt=0, strict=True)]


class CartLine(BaseModel):
    product_id: int
    name: str
    unit_price_cents: int
    quantity: int
    line_total_cents: int
    # Stock now. It is not reserved for this cart; checkout checks it again.
    available_stock: int


class CartView(BaseModel):
    id: uuid.UUID
    status: CartStatus
    items: list[CartLine]
    # At current prices. The price charged is fixed only when checkout commits.
    subtotal_cents: int


CouponCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class CheckoutRequest(BaseModel):
    # Matched case-insensitively. Leave it out to check out without a coupon.
    coupon_code: CouponCode | None = None
    # The subtotal the client showed the shopper. If the subtotal at checkout is different
    # (a price changed), checkout fails with PRICE_CHANGED instead of charging it.
    expected_subtotal_cents: Annotated[int, Field(ge=0, strict=True)] | None = None


class OrderLine(BaseModel):
    """A cart line as it was at checkout. Later product changes do not change it."""

    model_config = ConfigDict(from_attributes=True)

    product_id: int
    product_name: str
    unit_price_cents: int
    quantity: int
    line_total_cents: int


class OrderView(BaseModel):
    """An order with the full calculation of its total: total = subtotal - discount."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    cart_id: uuid.UUID
    items: list[OrderLine]
    subtotal_cents: int
    coupon_code: str | None
    discount_percent: int | None
    discount_cents: int
    total_cents: int
    placed_at: datetime
