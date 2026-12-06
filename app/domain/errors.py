"""Error codes a client can branch on. main.py turns a DomainError into the JSON error shape."""

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    CART_NOT_FOUND = "CART_NOT_FOUND"
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
    CART_ALREADY_CHECKED_OUT = "CART_ALREADY_CHECKED_OUT"
    CART_EMPTY = "CART_EMPTY"
    COUPON_NOT_FOUND = "COUPON_NOT_FOUND"
    COUPON_ALREADY_REDEEMED = "COUPON_ALREADY_REDEEMED"
    PRICE_CHANGED = "PRICE_CHANGED"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    INVALID_MILESTONE = "INVALID_MILESTONE"
    MILESTONE_NOT_REACHED = "MILESTONE_NOT_REACHED"
    STOCK_WOULD_GO_NEGATIVE = "STOCK_WOULD_GO_NEGATIVE"


# 404: an id that does not exist. 422: input that can never be valid.
# 409: input that is valid, but conflicts with the current state (it may work later).
HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.CART_NOT_FOUND: 404,
    ErrorCode.PRODUCT_NOT_FOUND: 404,
    ErrorCode.INSUFFICIENT_STOCK: 409,
    ErrorCode.CART_ALREADY_CHECKED_OUT: 409,
    ErrorCode.CART_EMPTY: 422,
    ErrorCode.COUPON_NOT_FOUND: 422,
    ErrorCode.COUPON_ALREADY_REDEEMED: 409,
    ErrorCode.PRICE_CHANGED: 409,
    ErrorCode.ORDER_NOT_FOUND: 404,
    ErrorCode.INVALID_MILESTONE: 422,
    ErrorCode.MILESTONE_NOT_REACHED: 409,
    ErrorCode.STOCK_WOULD_GO_NEGATIVE: 409,
}


class DomainError(Exception):
    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def status_code(self) -> int:
        return HTTP_STATUS[self.code]
