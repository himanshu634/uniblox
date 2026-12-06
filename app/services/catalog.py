from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Product
from app.schemas import ProductOut


def list_products(session: Session) -> list[ProductOut]:
    with session.begin():
        products = session.scalars(select(Product).order_by(Product.id))
        return [ProductOut.model_validate(product) for product in products]
