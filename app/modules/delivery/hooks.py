"""What an order's status change means for delivery (called by orders.service._apply,
inside the same transaction and while it holds the order's row lock)."""

from sqlalchemy.orm import Session

from app.modules.delivery import capacity
from app.modules.delivery.availability import invalidate
from app.modules.delivery.dispatcher import on_delivered
from app.modules.orders.model import Order, OrderStatus
from app.modules.orders.state_machine import FAILED_ENDINGS, RELEASE_CAPACITY_FROM

# Changes that can turn a slot from NOT AVAILABLE to AVAILABLE or back.
CHANGES_SLOTS = FAILED_ENDINGS | {OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED}


def on_status_change(db: Session, order: Order, previous: OrderStatus, target: OrderStatus) -> None:
    if target in FAILED_ENDINGS and previous in RELEASE_CAPACITY_FROM:
        # Payment failed or expired, the restaurant rejected it, or it was
        # cancelled before cooking began: the kitchen gets the place back.
        capacity.release(db, order)
    if target is OrderStatus.DELIVERED:
        on_delivered(db, order)
    if target in CHANGES_SLOTS:
        invalidate(db)
