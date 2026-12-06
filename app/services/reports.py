"""The administrator's summary report. It only reads, and it reads one snapshot.

The report runs several queries. At the default read committed level, each query sees the
data as of its own start, so a checkout that commits between two queries would be counted
by one and not the other, and the report would not add up. A REPEATABLE READ transaction
sees one snapshot for all of its queries, and READ ONLY makes Postgres refuse any write.
"""

from sqlalchemy import BigInteger, cast, func, select
from sqlalchemy.orm import Session

from app.models import Coupon, Order, OrderItem, Product
from app.schemas import CouponCounts, ProductSales, ReportView


def report(session: Session) -> ReportView:
    with session.begin():
        # Set before the first query, which is when Postgres takes the snapshot.
        session.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        orders_placed, gross, discounts, net = _order_totals(session)
        return ReportView(
            orders_placed=orders_placed,
            gross_revenue_cents=gross,
            discounts_cents=discounts,
            net_revenue_cents=net,
            products=_product_sales(session),
            coupons=_coupon_counts(session),
        )


def _sum_cents(column) -> object:
    """SUM of a BIGINT column as a BIGINT, and 0 when there are no rows.

    Postgres returns SUM(bigint) as NUMERIC, which Python would get as a Decimal.
    """
    return cast(func.coalesce(func.sum(column), 0), BigInteger)


def _order_totals(session: Session) -> tuple[int, int, int, int]:
    row = session.execute(
        select(
            func.count(),
            _sum_cents(Order.subtotal_cents),
            _sum_cents(Order.discount_cents),
            _sum_cents(Order.total_cents),
        ).select_from(Order)
    ).one()
    return tuple(row)


def _product_sales(session: Session) -> list[ProductSales]:
    """Every product, including those that have not sold, by id."""
    rows = session.execute(
        select(
            Product.id,
            Product.name,
            func.coalesce(func.sum(OrderItem.quantity), 0),
            _sum_cents(OrderItem.line_total_cents),
        )
        .outerjoin(OrderItem, OrderItem.product_id == Product.id)
        .group_by(Product.id)
        .order_by(Product.id)
    )
    return [
        ProductSales(product_id=id_, name=name, quantity_sold=quantity, revenue_cents=revenue)
        for id_, name, quantity, revenue in rows
    ]


def _coupon_counts(session: Session) -> CouponCounts:
    generated, redeemed = session.execute(
        select(func.count(), func.count(Coupon.redeemed_at)).select_from(Coupon)
    ).one()
    return CouponCounts(generated=generated, available=generated - redeemed, redeemed=redeemed)
