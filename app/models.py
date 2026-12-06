"""Database tables. See docs/LLD.md section 3.

All money is integer cents in BIGINT columns. The CHECK and UNIQUE constraints here are the
database backstop for the invariants that the service code enforces first.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Integer,
    MetaData,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Stable constraint names, so Alembic migrations can refer to them.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class CartStatus(StrEnum):
    OPEN = "OPEN"
    CHECKED_OUT = "CHECKED_OUT"


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("unit_price_cents > 0", name="unit_price_positive"),
        CheckConstraint("stock >= 0", name="stock_not_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    unit_price_cents: Mapped[int] = mapped_column(BigInteger)
    stock: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Cart(Base):
    __tablename__ = "carts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    status: Mapped[CartStatus] = mapped_column(
        Enum(CartStatus, name="status", native_enum=False, create_constraint=True, length=20),
        default=CartStatus.OPEN,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", order_by="CartItem.product_id", cascade="all, delete-orphan"
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity_positive"),)

    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), primary_key=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer)

    cart: Mapped[Cart] = relationship(back_populates="items")
    product: Mapped[Product] = relationship()


class Coupon(Base):
    __tablename__ = "coupons"
    __table_args__ = (
        CheckConstraint("code = upper(code)", name="code_upper_case"),
        CheckConstraint("milestone_order_count > 0", name="milestone_positive"),
        CheckConstraint("percent_off BETWEEN 1 AND 100", name="percent_off_range"),
    )

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    # n, 2n, 3n ... Unique, so a milestone gets at most one coupon.
    milestone_order_count: Mapped[int] = mapped_column(Integer, unique=True)
    # Copied from x when the coupon is made, so a later change to x does not affect it.
    percent_off: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # NULL means available.
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("subtotal_cents >= 0", name="subtotal_not_negative"),
        CheckConstraint(
            "discount_cents >= 0 AND discount_cents <= subtotal_cents", name="discount_range"
        ),
        CheckConstraint("total_cents = subtotal_cents - discount_cents", name="total_matches"),
        # A coupon and its percent come together; with no coupon there is no discount.
        CheckConstraint(
            "(coupon_code IS NULL AND discount_percent IS NULL AND discount_cents = 0)"
            " OR (coupon_code IS NOT NULL AND discount_percent BETWEEN 1 AND 100)",
            name="coupon_fields_match",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Unique: a cart becomes at most one order. This is the retry guard.
    cart_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("carts.id"), unique=True)
    subtotal_cents: Mapped[int] = mapped_column(BigInteger)
    # Unique: a coupon is redeemed by at most one order.
    coupon_code: Mapped[str | None] = mapped_column(ForeignKey("coupons.code"), unique=True)
    discount_percent: Mapped[int | None] = mapped_column(Integer)
    discount_cents: Mapped[int] = mapped_column(BigInteger)
    total_cents: Mapped[int] = mapped_column(BigInteger)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", order_by="OrderItem.product_id", cascade="all, delete-orphan"
    )


class OrderItem(Base):
    """A copy of one cart line at checkout. Later product changes do not change it."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("unit_price_cents > 0", name="unit_price_positive"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "line_total_cents = unit_price_cents * quantity", name="line_total_matches"
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    product_name: Mapped[str] = mapped_column(Text)
    unit_price_cents: Mapped[int] = mapped_column(BigInteger)
    quantity: Mapped[int] = mapped_column(Integer)
    line_total_cents: Mapped[int] = mapped_column(BigInteger)

    order: Mapped[Order] = relationship(back_populates="items")
