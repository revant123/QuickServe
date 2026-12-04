"""Store insights for a store's managers (agentic AI, phase 4): how long the
kitchen takes, and what sells out. Deterministic SQL, no LLM, so the partner
Insights page works without an AI key, and the Store Manager assistant repeats
these numbers instead of computing its own.

Preparation time is ACCEPTED -> READY for each order, from its status events
(the same measure as the Sales and Performance pages). Medians, not averages:
one order forgotten on the counter for an hour shouldn't make a 15-minute
kitchen look like a 25-minute one. The 90th percentile shows the slow tail.
The promise is the store's own avg_prep_minutes setting, which the delivery
estimate shown to customers is built on.

A dish's time is the median of the orders that included it: a dish in slow
orders looks slow, even if another dish in them caused the wait. That's a
hint about where to look, not a verdict, and needs at least 3 orders.

Sold out: an inventory cycle runs from one restock to the next; sold_out_at is
when its stock first hit 0 (for the open cycle that's on menu_items). An item
that sells out again and again, soon after each restock, is one customers
wanted more of than the kitchen made.
"""

import statistics
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.numbers import percent
from app.database.session import transaction
from app.modules.menu.model import InventoryCycle, MenuItem
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderItem, OrderStatus, OrderStatusEvent
from app.modules.restaurants.model import Restaurant
from app.modules.restaurants.service import ensure_can_manage
from app.modules.reviews.labels import ReviewSummary, summary
from app.modules.users.model import User

MIN_ORDERS_PER_DISH = 3
TOP = 5


def _one_decimal(value) -> float | None:
    return round(float(value), 1) if value is not None else None


class HourRow(BaseModel):
    hour: int  # 0-23, in the store's time zone: when the order was accepted
    orders: int
    median_minutes: float


class DishPrep(BaseModel):
    name: str
    orders: int
    median_minutes: float


class PrepReport(BaseModel):
    orders_measured: int  # accepted and marked READY in the period
    promised_minutes: int  # the store's preparation time setting
    median_minutes: float | None
    p90_minutes: float | None
    over_promise: int  # orders that took longer than the promise
    over_promise_percent: float | None
    by_hour: list[HourRow]
    slowest_dishes: list[DishPrep]  # in at least 3 measured orders, slowest first


class SoldOutItem(BaseModel):
    menu_item_id: uuid.UUID
    name: str
    times_sold_out: int  # stock cycles in the period that ran out
    restocks: int  # stock cycles that started in the period
    median_minutes_to_sell_out: int | None  # from restock to running out
    sold_out_now: bool
    last_sold_out_at: datetime


class SoldOutReport(BaseModel):
    items: list[SoldOutItem]  # most often first
    sold_out_now: int  # items whose current stock has run out


def prep(
    db: Session, store: Restaurant, since: datetime, until: datetime, settings: Settings | None = None
) -> PrepReport:
    settings = settings or get_settings()
    e = OrderStatusEvent
    accepted = func.min(e.created_at).filter(e.to_status == OrderStatus.ACCEPTED)
    ready = func.min(e.created_at).filter(e.to_status == OrderStatus.READY)
    per_order = (
        select(
            e.order_id.label("order_id"),
            accepted.label("accepted_at"),
            (func.extract("epoch", ready - accepted) / 60).label("minutes"),
        )
        .join(Order, Order.id == e.order_id)
        .where(Order.restaurant_id == store.id)
        .group_by(e.order_id)
        # ready >= accepted: an order whose events are out of order (a data fix, a
        # clock problem) is left out rather than shown as a negative time.
        .having(ready.is_not(None), accepted.is_not(None), ready >= accepted, accepted >= since, accepted < until)
        .subquery("per_order")
    )
    m = per_order.c.minutes
    measured, median, p90, over = db.execute(
        select(
            func.count(),
            func.percentile_cont(0.5).within_group(m),
            func.percentile_cont(0.9).within_group(m),
            func.count().filter(m > store.avg_prep_minutes),
        ).select_from(per_order)
    ).one()

    hour = func.extract("hour", func.timezone(settings.pricing_timezone, per_order.c.accepted_at))
    by_hour = db.execute(
        select(hour.label("hour"), func.count(), func.percentile_cont(0.5).within_group(m))
        .group_by(hour)
        .order_by(hour)
    ).all()

    dish_median = func.percentile_cont(0.5).within_group(m)
    dishes = db.execute(
        select(OrderItem.item_name, func.count(func.distinct(per_order.c.order_id)), dish_median)
        .join(per_order, per_order.c.order_id == OrderItem.order_id)
        .group_by(OrderItem.item_name)
        .having(func.count(func.distinct(per_order.c.order_id)) >= MIN_ORDERS_PER_DISH)
        .order_by(dish_median.desc(), OrderItem.item_name)
        .limit(TOP)
    ).all()

    return PrepReport(
        orders_measured=measured,
        promised_minutes=store.avg_prep_minutes,
        median_minutes=_one_decimal(median),
        p90_minutes=_one_decimal(p90),
        over_promise=over,
        over_promise_percent=percent(over, measured),
        by_hour=[HourRow(hour=int(h), orders=n, median_minutes=_one_decimal(md)) for h, n, md in by_hour],
        slowest_dishes=[DishPrep(name=name, orders=n, median_minutes=_one_decimal(md)) for name, n, md in dishes],
    )


def sold_out(db: Session, store: Restaurant, since: datetime, until: datetime) -> SoldOutReport:
    c, m = InventoryCycle, MenuItem
    is_open = c.closed_at.is_(None)
    sold_out_at = case((is_open, m.sold_out_at), else_=c.sold_out_at)
    rows = db.execute(
        select(m.id, m.name, c.started_at, sold_out_at.label("sold_out_at"), is_open.label("is_open"))
        .join(c, c.menu_item_id == m.id)
        .where(m.restaurant_id == store.id, m.track_stock.is_(True), c.started_at < until)
        .where((c.started_at >= since) | ((sold_out_at >= since) & (sold_out_at < until)))
    ).all()
    per_item: dict[uuid.UUID, dict] = {}
    for item_id, name, started, out_at, open_now in rows:
        it = per_item.setdefault(item_id, {"name": name, "restocks": 0, "outs": [], "now": False})
        if started >= since:
            it["restocks"] += 1
        if out_at is not None and since <= out_at < until:
            it["outs"].append((started, out_at))
            if open_now:
                it["now"] = True
    items = [
        SoldOutItem(
            menu_item_id=item_id,
            name=it["name"],
            times_sold_out=len(it["outs"]),
            restocks=it["restocks"],
            median_minutes_to_sell_out=round(
                statistics.median((out - start).total_seconds() / 60 for start, out in it["outs"])
            ),
            sold_out_now=it["now"],
            last_sold_out_at=max(out for _, out in it["outs"]),
        )
        for item_id, it in per_item.items()
        if it["outs"]
    ]
    items.sort(key=lambda i: (-i.times_sold_out, i.median_minutes_to_sell_out or 0, i.name))
    return SoldOutReport(items=items[:10], sold_out_now=sum(i.sold_out_now for i in items))


def period(now: datetime, days: int) -> tuple[datetime, datetime]:
    return now - timedelta(days=days), now


class StoreInsights(BaseModel):
    store_id: uuid.UUID
    store: str
    days: int
    since: datetime
    until: datetime
    prep: PrepReport
    sold_out: SoldOutReport
    reviews: ReviewSummary


def build(db: Session, store_id: uuid.UUID, user: User, days: int) -> StoreInsights:
    """The partner Insights page: the store's own managers, or an admin."""
    with transaction(db):
        place = ensure_can_manage(db, store_id, user)
        since, until = period(db_now(db), days)
        return StoreInsights(
            store_id=place.id,
            store=place.name,
            days=days,
            since=since,
            until=until,
            prep=prep(db, place, since, until),
            sold_out=sold_out(db, place, since, until),
            reviews=summary(db, place.id, days, until),
        )
