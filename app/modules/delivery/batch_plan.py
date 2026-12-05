"""The batching preview and check for admins (agentic AI, phase 5).

Read-only, and the same code dispatch runs: the same jobs (dispatcher.job_for),
the same rules (config.rules, capped by the biggest bag online), the same
planner (planning.build_batches, check_group) and the same "go now or wait"
decision (dispatcher.decision). Nothing here writes; dispatcher.make_batch and
dispatcher.run are the only ways a batch is made, and they check everything
again.

Kitchen and delivery capacity are not decided here. The kitchen limit is
checked when an order is placed (capacity.py); delivery slots come from rider
supply (availability.py) only when enforce_rider_capacity is on. The preview
reports that setting so nobody reads "no riders free" as "orders are being
refused".
"""

import uuid
from collections import Counter
from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.session import transaction
from app.modules.delivery import dispatcher
from app.modules.delivery.config import assumed_minutes, get_config, rules
from app.modules.delivery.config import travel as make_travel
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAssignment,
)
from app.modules.delivery.planning import GroupCheck, Job, build_batches, check_group
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.restaurants.model import Restaurant

LIMIT = 30


def minutes(delta) -> int:
    return round(delta.total_seconds() / 60)


def short(order_id) -> str:
    return "#" + str(order_id)[:8]


class BatchingSettings(BaseModel):
    max_batch_orders: int  # the setting
    max_batch_orders_now: int  # capped by the biggest bag of a rider online now
    batch_radius_km: float
    max_extra_minutes: float
    max_route_minutes: float
    batching_window_seconds: int
    enforce_rider_capacity: bool  # off: orders are accepted whatever the rider supply


class WaitingOrder(BaseModel):
    order_id: uuid.UUID
    ref: str  # #1a2b3c4d, as the admin pages show it
    restaurant: str
    ready_minutes: int  # since the kitchen marked it READY
    due_in_minutes: int  # until its promised delivery time (negative: already late)


class PlannedBatch(BaseModel):
    restaurant: str
    refs: list[str]
    order_ids: list[uuid.UUID]
    route_minutes: float
    extra_minutes: float
    goes_now: bool  # dispatch would finalize it on its next pass
    why: str  # full / waited the batching window / a promise is too close / waiting N s for a partner


class PendingBatch(BaseModel):
    batch_id: uuid.UUID
    restaurant: str
    orders: int
    waiting_minutes: int  # since it was made
    stage: str  # offered (a rider is deciding) or looking_for_rider
    turned_down_by: int


class BatchingPreview(BaseModel):
    generated_at: datetime
    settings: BatchingSettings
    riders_free: int
    free_by_bag: dict[str, int]  # bag size -> free riders
    waiting_orders: list[WaitingOrder]  # READY, no batch yet
    would_form: list[PlannedBatch]  # what the planner groups them into right now
    pending_batches: list[PendingBatch]  # batched, waiting for a rider


def _ready_unbatched(db: Session):
    ready_at = (
        select(func.max(OrderStatusEvent.created_at))
        .where(OrderStatusEvent.order_id == Order.id, OrderStatusEvent.to_status == OrderStatus.READY)
        .correlate(Order)
        .scalar_subquery()
    )
    live = (
        select(DeliveryBatchOrder.order_id)
        .where(DeliveryBatchOrder.order_id == Order.id, DeliveryBatchOrder.released_at.is_(None))
        .exists()
    )
    return db.execute(
        select(Order, Restaurant, ready_at.label("ready_at"))
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.status == OrderStatus.READY, Order.rider_id.is_(None), ~live)
        .order_by(Order.restaurant_id, Order.created_at)
    ).all()


def preview(db: Session, settings: Settings | None = None) -> BatchingPreview:
    settings = settings or get_settings()
    with transaction(db):
        now = db_now(db)
        cfg = get_config(db)
        travel = make_travel(cfg, settings)
        bag = dispatcher.online_capacity(db, now, cfg)
        rule = rules(cfg, bag or cfg.max_batch_orders)
        free = dispatcher.free_riders(db, now, cfg)
        rows = _ready_unbatched(db)

        waiting, by_restaurant, since, names = [], {}, {}, {}
        for order, restaurant, ready_at in rows:
            job = (
                dispatcher.job_for(order, restaurant, now) if restaurant.latitude and order.delivery_latitude else None
            )
            waiting.append(
                WaitingOrder(
                    order_id=order.id,
                    ref=short(order.id),
                    restaurant=restaurant.name,
                    ready_minutes=minutes(now - (ready_at or order.created_at)),
                    due_in_minutes=minutes((order.slot_end or order.created_at + timedelta(minutes=60)) - now),
                )
            )
            if job:
                by_restaurant.setdefault(restaurant.id, []).append(job)
                since[order.id] = ready_at or order.created_at
                names[restaurant.id] = restaurant.name

        planned = []
        for restaurant_id, jobs in by_restaurant.items():
            for b in build_batches(jobs, rule, travel):
                waited = (now - min(since[j.order_id] for j in b.jobs)).total_seconds()
                goes, why = dispatcher.decision(b, waited, cfg, rule.max_batch_orders, assumed_minutes(cfg), False)
                planned.append(
                    PlannedBatch(
                        restaurant=names[restaurant_id],
                        refs=[short(j.order_id) for j in b.jobs],
                        order_ids=[j.order_id for j in b.jobs],
                        route_minutes=round(b.route_minutes, 1),
                        extra_minutes=round(b.extra_minutes, 1),
                        goes_now=goes,
                        why=why,
                    )
                )

        pending_rows = db.execute(
            select(DeliveryBatch, Restaurant.name)
            .join(Restaurant, Restaurant.id == DeliveryBatch.restaurant_id)
            .where(DeliveryBatch.status == BatchStatus.PENDING)
            .order_by(DeliveryBatch.deliver_by)
            .limit(LIMIT)
        ).all()
        pending = []
        for batch, name in pending_rows:
            history = [
                st
                for (st,) in db.execute(
                    select(RiderAssignment.status).where(RiderAssignment.batch_id == batch.id)
                ).all()
            ]
            size = db.execute(
                select(func.count()).where(
                    DeliveryBatchOrder.batch_id == batch.id, DeliveryBatchOrder.released_at.is_(None)
                )
            ).scalar_one()
            pending.append(
                PendingBatch(
                    batch_id=batch.id,
                    restaurant=name,
                    orders=size,
                    waiting_minutes=minutes(now - batch.created_at),
                    stage="offered" if AssignmentStatus.OFFERED in history else "looking_for_rider",
                    turned_down_by=sum(st in (AssignmentStatus.REJECTED, AssignmentStatus.CANCELLED) for st in history),
                )
            )

    return BatchingPreview(
        generated_at=now,
        settings=BatchingSettings(
            max_batch_orders=cfg.max_batch_orders,
            max_batch_orders_now=rule.max_batch_orders,
            batch_radius_km=rule.batch_radius_km,
            max_extra_minutes=rule.max_extra_minutes,
            max_route_minutes=rule.max_route_minutes,
            batching_window_seconds=cfg.batching_window_seconds,
            enforce_rider_capacity=cfg.enforce_rider_capacity,
        ),
        riders_free=len(free),
        free_by_bag={str(k): v for k, v in sorted(Counter(p.max_orders for p in free).items())},
        waiting_orders=waiting[:LIMIT],
        would_form=planned[:LIMIT],
        pending_batches=pending,
    )


def check(db: Session, order_ids: list[uuid.UUID], settings: Settings | None = None) -> tuple[GroupCheck, list[str]]:
    """Could these READY orders go out as one trip right now? Every rule, with
    numbers. Also returns problems that stop them being batched at all (not
    READY, already has a rider, already in a batch)."""
    settings = settings or get_settings()
    with transaction(db):
        now = db_now(db)
        cfg = get_config(db)
        rows = db.execute(
            select(Order, Restaurant)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(Order.id.in_(order_ids))
        ).all()
        batched = set(
            db.execute(
                select(DeliveryBatchOrder.order_id).where(
                    DeliveryBatchOrder.order_id.in_(order_ids), DeliveryBatchOrder.released_at.is_(None)
                )
            ).scalars()
        )
        problems = []
        jobs: list[Job] = []
        for order, restaurant in rows:
            if order.status is not OrderStatus.READY:
                problems.append(f"{short(order.id)} isn't ready yet ({order.status.value.lower()}).")
            elif order.rider_id is not None:
                problems.append(f"{short(order.id)} already has a rider.")
            elif order.id in batched:
                problems.append(f"{short(order.id)} is already in a batch.")
            if restaurant.latitude is not None and order.delivery_latitude is not None:
                jobs.append(dispatcher.job_for(order, restaurant, now))
        result = check_group(
            jobs,
            rules(cfg, dispatcher.online_capacity(db, now, cfg) or cfg.max_batch_orders),
            make_travel(cfg, settings),
        )
    return result, problems
