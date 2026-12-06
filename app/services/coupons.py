"""Coupon generation and listing. See docs/LLD.md section 5.

Every nth placed order earns one coupon. The administrator names the milestone (n, 2n,
3n ...) to reward. The milestone is the key of the request: asking again for a milestone
that already has its coupon returns that coupon, so a retry never makes a second one.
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


def generate_coupon(
    session: Session, milestone: int, every_n: int, percent_x: int
) -> tuple[CouponView, bool]:
    """Make the coupon for one milestone. Returns the coupon, and True if this call made it.

    If the milestone already has its coupon, that coupon comes back with False: the request
    is a retry, or a second administrator asked for the same milestone.

    Two requests for the same milestone at once would both find no coupon and both insert.
    The advisory lock makes the second wait until the first commits. This transaction runs
    at read committed, so the query after the lock sees the first request's coupon. The
    unique milestone column is the backstop if the lock were missing.
    """
    with session.begin():
        session.execute(select(func.pg_advisory_xact_lock(COUPON_GENERATION_LOCK)))

        # First, so a retry gets its coupon back even if n has changed since.
        existing = session.scalar(select(Coupon).where(Coupon.milestone_order_count == milestone))
        if existing is not None:
            order_id = session.scalar(select(Order.id).where(Order.coupon_code == existing.code))
            return _view(existing, order_id), False

        if milestone % every_n != 0:
            raise DomainError(
                ErrorCode.INVALID_MILESTONE,
                f"Milestones are multiples of {every_n}; {milestone} is not one.",
                {"milestone_order_count": milestone, "every_n": every_n},
            )
        orders_placed = session.scalar(select(func.count()).select_from(Order))
        if orders_placed < milestone:
            raise DomainError(
                ErrorCode.MILESTONE_NOT_REACHED,
                f"Milestone {milestone} is not reached: {orders_placed} orders placed.",
                {"milestone_order_count": milestone, "orders_placed": orders_placed},
            )

        coupon = Coupon(
            code="".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH)),
            milestone_order_count=milestone,
            percent_off=percent_x,
        )
        session.add(coupon)
        session.flush()
        return _view(coupon, order_id=None), True


def list_coupons(session: Session) -> list[CouponView]:
    """Every coupon, lowest milestone first, with the order that used it."""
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
