"""Store performance over a period: one query for any number of stores.

Used by the admin (owner-wise: every store assigned to one owner) and by the
store owner (the store they've selected). Only paid orders count: the
restaurant never sees unpaid ones. "Completion rate" is delivered / finished
(delivered + cancelled + rejected), so orders still cooking don't drag it down.
"""

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.money import rupees
from app.database.session import transaction
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.orders.state_machine import AUTO_REJECT_REASON
from app.modules.restaurants.model import Restaurant
from app.modules.restaurants.service import ensure_can_manage
from app.modules.stores.model import StoreManagerAssignment
from app.modules.stores.schema import PerformanceReport, StorePerformance
from app.modules.users.model import User

NEVER_SEEN = (OrderStatus.PLACED, OrderStatus.PAYMENT_FAILED)


def _report(db: Session, stores: list[Restaurant], days: int, primary: dict | None = None) -> PerformanceReport:
    until = db_now(db)
    since = until - timedelta(days=days)
    ids = [s.id for s in stores]
    in_period = and_(
        Order.restaurant_id.in_(ids),
        Order.created_at >= since,
        Order.created_at < until,
        Order.status.not_in(NEVER_SEEN),
    )
    delivered = Order.status == OrderStatus.DELIVERED
    lost = Order.status.in_((OrderStatus.CANCELLED, OrderStatus.REJECTED))
    rows = {
        r[0]: r[1:]
        for r in db.execute(
            select(
                Order.restaurant_id,
                func.count(),
                func.count().filter(delivered),
                func.count().filter(lost),
                func.count().filter(Order.status == OrderStatus.REJECTED, Order.cancel_reason == AUTO_REJECT_REASON),
                func.coalesce(func.sum(Order.item_total + Order.packaging_charge).filter(delivered), 0),
            )
            .where(in_period)
            .group_by(Order.restaurant_id)
        ).all()
    }
    # Kitchen speed, ACCEPTED -> READY per order, averaged per store.
    accepted = func.min(OrderStatusEvent.created_at).filter(OrderStatusEvent.to_status == OrderStatus.ACCEPTED)
    ready = func.min(OrderStatusEvent.created_at).filter(OrderStatusEvent.to_status == OrderStatus.READY)
    per_order = (
        select(Order.restaurant_id.label("store_id"), (func.extract("epoch", ready - accepted) / 60).label("minutes"))
        .join(Order, Order.id == OrderStatusEvent.order_id)
        .where(in_period)
        .group_by(Order.restaurant_id, OrderStatusEvent.order_id)
        .having(ready.is_not(None), accepted.is_not(None))
        .subquery()
    )
    prep = dict(
        db.execute(select(per_order.c.store_id, func.avg(per_order.c.minutes)).group_by(per_order.c.store_id)).all()
    )

    def one(store_id, name, counts, is_primary=None, rating=None, rating_count=0, prep_minutes=None):
        orders, n_delivered, n_lost, missed, sales = counts
        sales = Decimal(sales)
        finished = n_delivered + n_lost
        return StorePerformance(
            store_id=store_id,
            name=name,
            is_primary=is_primary,
            orders=orders,
            delivered=n_delivered,
            cancelled_or_rejected=n_lost,
            missed=missed,
            food_sales=rupees(sales),
            avg_order_value=rupees(sales / n_delivered) if n_delivered else None,
            avg_prep_minutes=round(float(prep_minutes), 1) if prep_minutes is not None else None,
            completion_rate=round(n_delivered / finished, 3) if finished else None,
            rating=rating,
            rating_count=rating_count,
        )

    zero = (0, 0, 0, 0, 0)
    items = [
        one(
            s.id,
            s.name,
            rows.get(s.id, zero),
            (primary or {}).get(s.id),
            s.rating,
            s.rating_count,
            prep.get(s.id),
        )
        for s in stores
    ]
    totals = None
    if len(items) > 1:
        summed = tuple(sum(c[i] for c in (rows.get(s.id, zero) for s in stores)) for i in range(5))
        weighted = [(p, rows.get(sid, zero)[2]) for sid, p in prep.items()]
        weight = sum(w for _, w in weighted)
        avg_prep = sum(float(p) * w for p, w in weighted) / weight if weight else None
        totals = one(uuid.UUID(int=0), "All stores", summed, prep_minutes=avg_prep)
    return PerformanceReport(days=days, since=since, until=until, stores=items, totals=totals)


def for_owner(db: Session, owner_id: uuid.UUID, days: int) -> PerformanceReport:
    """Admin: every store assigned to this owner (primary first)."""
    with transaction(db):
        rows = db.execute(
            select(Restaurant, StoreManagerAssignment.is_primary)
            .join(StoreManagerAssignment, StoreManagerAssignment.store_id == Restaurant.id)
            .where(StoreManagerAssignment.manager_id == owner_id)
            .order_by(StoreManagerAssignment.is_primary.desc(), Restaurant.name)
        ).all()
        return _report(db, [r for r, _ in rows], days, {r.id: p for r, p in rows})


def for_store(db: Session, store_id: uuid.UUID, user: User, days: int) -> PerformanceReport:
    """The store's own managers (or an admin): one store."""
    with transaction(db):
        store = ensure_can_manage(db, store_id, user)
        return _report(db, [store], days)
