from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Product
from app.seed import PRODUCTS, seed


def test_seed_meets_the_brief(db: Session):
    assert seed(db) == len(PRODUCTS)

    products = db.scalars(select(Product)).all()
    assert len(products) >= 5
    assert any(product.stock <= 5 for product in products), "need one limited-stock product"


def test_seed_twice_keeps_changed_stock(db: Session):
    seed(db)
    db.execute(update(Product).where(Product.name == "Limited edition hoodie").values(stock=0))
    db.commit()

    assert seed(db) == 0
    assert db.scalar(select(Product.stock).where(Product.name == "Limited edition hoodie")) == 0
    assert len(db.scalars(select(Product)).all()) == len(PRODUCTS)
