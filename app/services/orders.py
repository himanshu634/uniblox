"""Reading orders. An order only ever holds what was copied into it at checkout."""

import uuid

from sqlalchemy.orm import Session

from app.domain.errors import DomainError, ErrorCode
from app.models import Order
from app.schemas import OrderView


def get_order(session: Session, order_id: uuid.UUID) -> OrderView:
    with session.begin():
        order = session.get(Order, order_id)
        if order is None:
            raise DomainError(
                ErrorCode.ORDER_NOT_FOUND,
                f"Order {order_id} does not exist.",
                {"order_id": order_id},
            )
        return OrderView.model_validate(order)
