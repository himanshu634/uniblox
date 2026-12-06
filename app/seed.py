"""Seed the catalogue with sample products. Run with `make seed` (python -m app.seed).

Safe to run more than once: it inserts the products only when the products table is empty,
so it never overwrites prices or stock that changed after the first run.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import Product

# (name, unit price in cents, stock)
PRODUCTS = [
    ("Classic T-shirt", 1999, 100),
    ("Denim jeans", 4999, 50),
    ("Running shoes", 8999, 25),
    ("Canvas tote bag", 1499, 200),
    ("Wool beanie", 2499, 40),
    # Limited stock: two carts can compete for the last units.
    ("Limited edition hoodie", 7999, 2),
]


def seed(session: Session) -> int:
    """Insert the sample products if there are none. Returns how many were inserted."""
    if session.scalar(select(func.count()).select_from(Product)):
        return 0
    session.add_all(
        Product(name=name, unit_price_cents=price, stock=stock) for name, price, stock in PRODUCTS
    )
    session.commit()
    return len(PRODUCTS)


def main() -> None:
    with SessionLocal() as session:
        inserted = seed(session)
    if inserted:
        print(f"Seeded {inserted} products.")
    else:
        print("Products already exist; nothing seeded.")


if __name__ == "__main__":
    main()
