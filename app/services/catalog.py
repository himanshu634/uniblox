from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.domain.errors import DomainError, ErrorCode
from app.models import Product
from app.schemas import ProductOut


def list_products(session: Session) -> list[ProductOut]:
    with session.begin():
        products = session.scalars(select(Product).order_by(Product.id))
        return [ProductOut.model_validate(product) for product in products]


def update_product(
    session: Session,
    product_id: int,
    unit_price_cents: int | None = None,
    stock_change: int | None = None,
) -> ProductOut:
    """Set a new price, add to or take from the stock, or both, in one statement.

    The stock change is applied in the database (`stock = stock + change`), guarded so the
    stock cannot go below zero. The UPDATE locks the row, so it waits for a checkout that
    holds the product, and two changes at once both count.
    """
    values = {}
    if unit_price_cents is not None:
        values["unit_price_cents"] = unit_price_cents
    if stock_change is not None:
        values["stock"] = Product.stock + stock_change
    with session.begin():
        changed = session.scalar(
            update(Product)
            .where(Product.id == product_id, Product.stock + (stock_change or 0) >= 0)
            .values(values)
            .returning(Product)
            .execution_options(populate_existing=True)
        )
        if changed is not None:
            return ProductOut.model_validate(changed)
        product = session.get(Product, product_id)
        if product is None:
            raise DomainError(
                ErrorCode.PRODUCT_NOT_FOUND,
                f"Product {product_id} does not exist.",
                {"product_id": product_id},
            )
        raise DomainError(
            ErrorCode.STOCK_WOULD_GO_NEGATIVE,
            f"Product {product_id} has {product.stock} in stock; cannot take {-stock_change}.",
            {"product_id": product_id, "stock": product.stock, "stock_change": stock_change},
        )
