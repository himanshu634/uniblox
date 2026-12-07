"""Administrator endpoints. There is no authentication: everything under /admin is
treated as an administrator operation."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.shop import ProductId
from app.db import SessionDep
from app.domain.config import Settings, get_settings
from app.domain.errors import ErrorCode
from app.schemas import (
    ConfigView,
    CouponView,
    GenerateCouponRequest,
    PatchProductRequest,
    ProductOut,
    ReportView,
    error_responses,
)
from app.services import catalog, coupons, reports

router = APIRouter(prefix="/admin", tags=["admin"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


@router.post(
    "/coupons",
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": CouponView, "description": "The milestone already has this coupon"},
        **error_responses(
            ErrorCode.VALIDATION_ERROR,
            ErrorCode.INVALID_MILESTONE,
            ErrorCode.MILESTONE_NOT_REACHED,
        ),
    },
)
def generate_coupon(
    body: GenerateCouponRequest, response: Response, session: SessionDep, settings: SettingsDep
) -> CouponView:
    """Make the coupon for one order milestone (n, 2n, 3n ...). 201 with the new coupon.

    Safe to retry: if the milestone already has its coupon, the response is 200 with that
    coupon, and nothing new is made."""
    coupon, created = coupons.generate_coupon(
        session, body.milestone_order_count, settings.coupon_every_n, settings.coupon_percent_x
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return coupon


@router.get("/coupons")
def list_coupons(session: SessionDep) -> list[CouponView]:
    """Every coupon with its status and, once redeemed, the order that used it."""
    return coupons.list_coupons(session)


@router.get("/config")
def get_config(settings: SettingsDep) -> ConfigView:
    """The coupon rule's n and x, as the server reads them from the environment."""
    return ConfigView(
        coupon_every_n=settings.coupon_every_n, coupon_percent_x=settings.coupon_percent_x
    )


@router.get("/report")
def get_report(session: SessionDep) -> ReportView:
    """Sales, discounts and coupons, read from one snapshot. It never changes anything."""
    return reports.report(session)


@router.patch(
    "/products/{product_id}",
    responses=error_responses(
        ErrorCode.VALIDATION_ERROR,
        ErrorCode.PRODUCT_NOT_FOUND,
        ErrorCode.STOCK_WOULD_GO_NEGATIVE,
    ),
)
def update_product(
    product_id: ProductId, body: PatchProductRequest, session: SessionDep
) -> ProductOut:
    """Set a new price, change the stock by an amount, or both. Placed orders keep the
    prices they were charged; open carts see the new price."""
    return catalog.update_product(session, product_id, body.unit_price_cents, body.stock_change)
