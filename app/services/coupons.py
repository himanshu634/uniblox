"""Coupon generation and listing. See docs/LLD.md section 5.

Every nth placed order earns one coupon. An administrator generates them one call at a
time, oldest milestone first, so a milestone the administrator missed can still be claimed.
"""

import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.errors import DomainError, ErrorCode
from app.models import Coupon, Order
from app.schemas import CouponStatus, CouponView

# The key of the Postgres advisory lock that lets one generator run at a time. Any fixed
# number works, as long as nothing else uses it.
COUPON_GENERATION_LOCK = 7_340_001

# Upper case, without the look-alikes 0/O and 1/I/L.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 10


def generate_coupon(session: Session, every_n: int, percent_x: int) -> CouponView:
    """Make the coupon for the oldest milestone (n, 2n, 3n ...) that has none yet.

    Two generators at once would both pick the same milestone. The advisory lock makes
    the second wait until the first commits. This transaction runs at read committed, so
    the queries after the lock see the first generator's coupon, and the second picks the
    next milestone. The unique milestone column is the backstop if the lock were missing.
    """
    with session.begin():
        session.execute(select(func.pg_advisory_xact_lock(COUPON_GENERATION_LOCK)))
        orders_placed = session.scalar(select(func.count()).select_from(Order))
        rewarded = set(session.scalars(select(Coupon.milestone_order_count)))

        open_milestones = [
            k * every_n
            for k in range(1, orders_placed // every_n + 1)
            if k * every_n not in rewarded
        ]
        if not open_milestones:
            next_milestone = (orders_placed // every_n + 1) * every_n
            while next_milestone in rewarded:
                next_milestone += every_n
            raise DomainError(
                ErrorCode.NO_ELIGIBLE_MILESTONE,
                f"No milestone is waiting for a coupon: {orders_placed} orders placed,"
                f" the next coupon comes at {next_milestone}.",
                {"orders_placed": orders_placed, "next_milestone": next_milestone},
            )

        coupon = Coupon(
            code="".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH)),
            milestone_order_count=open_milestones[0],
            percent_off=percent_x,
        )
        session.add(coupon)
        session.flush()
        return _view(coupon, order_id=None)


def list_coupons(session: Session) -> list[CouponView]:
    """Every coupon, oldest milestone first, with the order that used it."""
    with session.begin():
        rows = session.execute(
            select(Coupon, Order.id)
            .outerjoin(Order, Order.coupon_code == Coupon.code)
            .order_by(Coupon.milestone_order_count)
        )
        return [_view(coupon, order_id) for coupon, order_id in rows]


def _view(coupon: Coupon, order_id) -> CouponView:
    return CouponView(
        code=coupon.code,
        milestone_order_count=coupon.milestone_order_count,
        percent_off=coupon.percent_off,
        status=CouponStatus.AVAILABLE if coupon.redeemed_at is None else CouponStatus.REDEEMED,
        created_at=coupon.created_at,
        redeemed_at=coupon.redeemed_at,
        order_id=order_id,
    )
