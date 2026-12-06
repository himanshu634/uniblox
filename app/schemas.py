"""Request and response bodies of the HTTP API. Services return these models."""

import uuid
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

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
