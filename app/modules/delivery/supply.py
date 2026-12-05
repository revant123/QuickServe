"""A snapshot of the delivery operation right now, as the planner needs it.

  riders: online riders (fresh heartbeat), each with when they'll be free and
          where they'll be, after the work they already have
  jobs:   every order that still needs a rider and isn't on one's plate yet

The planner (planning.py) then answers "can these riders deliver all these
jobs on time?" Everything here is read-only.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.delivery.config import assumed_minutes
from app.modules.delivery.model import (
    AssignmentStatus,
    DeliveryBatchOrder,
    DispatchConfig,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.planning import Job, RiderState, Travel
from app.modules.orders.model import Order, OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

LIVE = (AssignmentStatus.OFFERED, AssignmentStatus.ACCEPTED)
# Orders that will need a rider. PLACED counts too: the customer is paying,
# and the plan must keep room for them (the kitchen reservation does the same).
NEEDS_RIDER = (OrderStatus.PLACED, OrderStatus.PAID, OrderStatus.ACCEPTED, OrderStatus.PREPARING, OrderStatus.READY)
# Orders a rider is carrying or about to collect.
ON_A_RIDER = (OrderStatus.ACCEPTED, OrderStatus.PREPARING, OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY)
# Orders from before Phase 18 have no window: promise them within an hour of ordering.
LEGACY_PROMISE = timedelta(minutes=60)


@dataclass
class Snapshot:
    now: datetime
    riders: list[RiderState]
    jobs: list[Job]

    def fresh_riders(self) -> list[RiderState]:
        """A copy the planner can move around without touching the snapshot."""
        return [replace(r) for r in self.riders]


def point(lat, lng) -> tuple[float, float]:
    return (float(lat), float(lng))


def drop_of(order: Order) -> tuple[float, float] | None:
    """Where the order goes. None for orders placed before orders stored the
    delivery point (2026-11-18): the planner can't route those."""
    if order.delivery_latitude is None or order.delivery_longitude is None:
        return None
    return point(order.delivery_latitude, order.delivery_longitude)


def estimate_ready(order: Order, restaurant: Restaurant, now: datetime, travel: Travel) -> datetime:
    """When the food will be packed.

    READY: now. Cooking or not started: created + the restaurant's average prep
    time (never in the past). A booked later slot: the kitchen times it to be
    ready just as the rider must leave, so it isn't cold on arrival.
    """
    if order.status is OrderStatus.READY:
        return now
    ready = max(now, order.created_at + timedelta(minutes=restaurant.avg_prep_minutes))
    drop = drop_of(order)
    # No delivery point (an older order): keep the cooking estimate alone.
    if not order.is_asap and order.slot_start is not None and drop is not None:
        leave_by = order.slot_start - timedelta(minutes=travel(point(restaurant.latitude, restaurant.longitude), drop))
        ready = max(ready, leave_by)
    return ready


def earliest_arrival(order: Order) -> datetime:
    """The start of the window the customer wants the food in. A booked later
    slot: its start (not before). As soon as possible: any time from the moment
    they ordered. (Its slot is only the promise's END: an ASAP order arriving
    in the slot before is early, which the customer is glad of.)"""
    if order.is_asap or order.slot_start is None:
        return order.created_at
    return order.slot_start


def job_for(order: Order, restaurant: Restaurant, now: datetime, travel: Travel) -> Job:
    deadline = order.slot_end or order.created_at + LEGACY_PROMISE
    return Job(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        pickup=point(restaurant.latitude, restaurant.longitude),
        drop=point(order.delivery_latitude, order.delivery_longitude),
        ready_at=estimate_ready(order, restaurant, now, travel),
        window_start=earliest_arrival(order),
        deadline=deadline,
    )


def _finish(position, orders: list[tuple[Order, Restaurant]], now, travel, handover, assumed) -> tuple[datetime, tuple]:
    """When a rider carrying these orders will be free, and where.

    Not picked up yet: ride to the restaurant, wait for the food, then every
    door in turn. Already picked up: straight to the doors.
    """
    t, pos = now, position
    waiting = [(o, r) for o, r in orders if o.status is not OrderStatus.OUT_FOR_DELIVERY]
    if waiting:
        restaurant = waiting[0][1]
        pickup = point(restaurant.latitude, restaurant.longitude)
        ride = assumed if pos is None else travel(pos, pickup)
        food = max(estimate_ready(o, r, now, travel) for o, r in waiting)
        t, pos = max(now + timedelta(minutes=ride), food), pickup
    for o, _ in orders:
        drop = drop_of(o)  # None for an older order: that leg takes the assumed time
        if pos is not None and drop is not None:
            t += timedelta(minutes=travel(pos, drop))
        else:
            t += timedelta(minutes=assumed)
        t += timedelta(minutes=handover)
        pos = drop
    return t, pos


def snapshot(db: Session, now: datetime, cfg: DispatchConfig, travel: Travel) -> Snapshot:
    handover, assumed = float(cfg.handover_minutes), assumed_minutes(cfg)

    # 1. Who is online. A rider whose app stopped reporting is treated as offline.
    profiles = (
        db.execute(
            select(RiderProfile)
            .join(User, User.id == RiderProfile.user_id)
            .where(
                RiderProfile.is_online,
                RiderProfile.last_seen_at >= now - timedelta(minutes=cfg.rider_stale_minutes),
                RiderProfile.account_status == RiderAccountStatus.ACTIVE,  # only riders allowed to work count
                User.role == Role.RIDER,
            )
        )
        .scalars()
        .all()
    )

    # 2. What each rider already has: their live batch (offered or accepted),
    # or a single order claimed before Phase 18.
    carrying: dict = {}
    live_rows = db.execute(
        select(RiderAssignment.rider_id, Order, Restaurant)
        .join(DeliveryBatchOrder, DeliveryBatchOrder.batch_id == RiderAssignment.batch_id)
        .join(Order, Order.id == DeliveryBatchOrder.order_id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(
            RiderAssignment.status.in_(LIVE),
            DeliveryBatchOrder.released_at.is_(None),
            Order.status.in_(ON_A_RIDER),
        )
        .order_by(DeliveryBatchOrder.sequence)
    ).all()
    in_live_batch = set()
    for rider_id, order, restaurant in live_rows:
        carrying.setdefault(rider_id, []).append((order, restaurant))
        in_live_batch.add(order.id)
    legacy = db.execute(
        select(Order, Restaurant)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.rider_id.is_not(None), Order.status.in_(ON_A_RIDER))
    ).all()
    for order, restaurant in legacy:
        if order.id not in in_live_batch:
            carrying.setdefault(order.rider_id, []).append((order, restaurant))
            in_live_batch.add(order.id)

    riders = []
    for p in profiles:
        position = None if p.latitude is None or p.longitude is None else point(p.latitude, p.longitude)
        free_at, end_position = now, position
        if p.user_id in carrying:
            free_at, end_position = _finish(position, carrying[p.user_id], now, travel, handover, assumed)
        riders.append(RiderState(p.user_id, end_position, free_at, p.max_orders))

    # 3. The work nobody has yet (including orders in a batch still waiting for a rider).
    open_rows = db.execute(
        select(Order, Restaurant)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(
            Order.rider_id.is_(None),
            Order.status.in_(NEEDS_RIDER),
            Restaurant.latitude.is_not(None),
            Order.delivery_latitude.is_not(None),  # older orders can't be routed (as in the dispatcher)
        )
    ).all()
    jobs = [job_for(o, r, now, travel) for o, r in open_rows if o.id not in in_live_batch]
    return Snapshot(now, riders, jobs)
