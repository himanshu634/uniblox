"""Request and response bodies of the HTTP API. Services return these models."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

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


class PatchProductRequest(BaseModel):
    """An administrator's change to a product. Send at least one field."""

    # The new price. Orders already placed keep the price they were charged.
    unit_price_cents: Annotated[int, Field(ge=1, le=2**63 - 1, strict=True)] | None = None
    # An amount to add to the stock (a restock) or to take from it (a negative number).
    # An amount, not a new value, so two changes at once cannot overwrite each other.
    stock_change: Annotated[int, Field(ge=-(2**31), le=2**31 - 1, strict=True)] | None = None

    @model_validator(mode="after")
    def changes_something(self) -> Self:
        if self.unit_price_cents is None and self.stock_change is None:
            raise ValueError("send unit_price_cents, stock_change or both")
        if self.stock_change == 0:
            raise ValueError("stock_change cannot be 0")
        return self


class GenerateCouponRequest(BaseModel):
    # The milestone to reward: n, 2n, 3n ... It is also what makes a retry safe: asking
    # again for a milestone that has its coupon returns that coupon instead of a new one.
    milestone_order_count: Annotated[int, Field(ge=1, le=2**31 - 1, strict=True)]


class CouponStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    REDEEMED = "REDEEMED"


class CouponView(BaseModel):
    code: str
    # The order count that earned this coupon: n, 2n, 3n ...
    milestone_order_count: int
    percent_off: int
    status: CouponStatus
    created_at: datetime
    redeemed_at: datetime | None
    # The order that used the coupon, or null while it is available.
    order_id: uuid.UUID | None


class ConfigView(BaseModel):
    """The coupon rule's settings, so a client can work out the milestones."""

    # n: every nth placed order earns one coupon.
    coupon_every_n: int
    # x: the percent off of each new coupon.
    coupon_percent_x: int


class ProductSales(BaseModel):
    product_id: int
    # The product's name now. Each order keeps the name it was sold under.
    name: str
    quantity_sold: int
    revenue_cents: int


class CouponCounts(BaseModel):
    generated: int
    available: int
    redeemed: int


class ReportView(BaseModel):
    """Totals over every placed order and every coupon, read from one snapshot."""

    orders_placed: int
    # The sum of the orders' subtotals, before discounts.
    gross_revenue_cents: int
    discounts_cents: int
    # gross_revenue_cents - discounts_cents: the sum of the orders' totals.
    net_revenue_cents: int
    products: list[ProductSales]
    coupons: CouponCounts
