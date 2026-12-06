"""Administrator endpoints. There is no authentication: everything under /admin is
treated as an administrator operation."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.shop import ProductId
from app.db import SessionDep
from app.domain.config import Settings, get_settings
from app.domain.errors import ErrorCode
from app.schemas import CouponView, PatchProductRequest, ProductOut, ReportView, error_responses
from app.services import catalog, coupons, reports

router = APIRouter(prefix="/admin", tags=["admin"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


@router.post(
    "/coupons",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(ErrorCode.NO_ELIGIBLE_MILESTONE),
)
def generate_coupon(session: SessionDep, settings: SettingsDep) -> CouponView:
    """Make one coupon for the oldest order milestone (n, 2n, 3n ...) that has none yet.

    409 NO_ELIGIBLE_MILESTONE when every milestone reached so far already has a coupon."""
    return coupons.generate_coupon(session, settings.coupon_every_n, settings.coupon_percent_x)


@router.get("/coupons")
def list_coupons(session: SessionDep) -> list[CouponView]:
    """Every coupon with its status and, once redeemed, the order that used it."""
    return coupons.list_coupons(session)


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
