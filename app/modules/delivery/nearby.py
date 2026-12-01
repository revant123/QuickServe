"""The rider's "orders near you" board, and taking a batch from it.

Push offers (dispatcher._make_offers) send one batch to one rider. The board
is the pull side: a rider says where they are, sees every batch waiting at
restaurants within their pickup radius, grouped by restaurant, and takes one.

Per restaurant the board shows two things:
  - finished trips: batches the dispatcher has finalized (greedy insertion,
    the delivery promises). Their orders, stop order and deadline are fixed.
  - packed orders not grouped yet: READY orders still inside the batching
    window (up to 75 s), waiting for a partner. Without these the board would
    sit empty for a minute and a half after the kitchen packs an order.
    Taking them (take_ready) runs the batcher for that restaurant first,
    sized to the rider's bag, so batching still happens BEFORE the rider
    accepts anything; it just doesn't wait any longer.
It also counts packed orders OUTSIDE the radius, so an empty board can say
"2 ready orders, the nearest 7.2 km away" rather than look broken.

Privacy, as for offers: restaurant, pay, item count and distance, but no
customer addresses until the rider has the batch.

Who wins when two people want the same batch:
  - two riders tap Take: the batch row is locked (SELECT ... FOR UPDATE) and
    must still be PENDING; the second finds it ASSIGNED and gets a 409.
  - the board vs a push offer to someone else: taking expires that offer
    (reason TAKEN) in the same transaction. Offer rows are locked before the
    batch row, all in one statement in id order, the same order accept() uses,
    so takers and accepters queue instead of deadlocking.
    Whichever commits first wins; the other's conditional UPDATE matches nothing.
  - the partial UNIQUE indexes (one live assignment per batch, one per rider)
    are the backstop if any of that were bypassed.
"""

import logging
import uuid
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import Conflict, NotFound
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery import dispatcher
from app.modules.delivery.config import get_config, road_km
from app.modules.delivery.dispatcher import TAKEN, _hand_over, kick
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.riders import NOT_ALLOWED_TO_WORK, profile_for
from app.modules.delivery.schema import NearbyBatch, NearbyBoard, NearbyRestaurant, NearbyWaiting
from app.modules.delivery.supply import point
from app.modules.menu import repository as menu_repo
from app.modules.orders.dispatch import ACTIVE, rider_pay_for
from app.modules.orders.model import Order, OrderItem, OrderStatus, OrderStatusEvent
from app.modules.orders.schema import GeoPoint
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import User

log = logging.getLogger("quickserve.dispatch")


def _km(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


def _busy(db: Session, rider: User) -> bool:
    """Holding an accepted batch, or an order from before batching."""
    accepted = exists().where(RiderAssignment.rider_id == rider.id, RiderAssignment.status == AssignmentStatus.ACCEPTED)
    carrying = exists().where(Order.rider_id == rider.id, Order.status.in_(ACTIVE))
    return bool(db.execute(select(accepted | carrying)).scalar_one())


def board(db: Session, rider: User, settings: Settings | None = None) -> NearbyBoard:
    settings = settings or get_settings()
    with transaction(db):
        profile = profile_for(db, rider)
        cfg = get_config(db)
        radius = float(cfg.rider_pickup_radius_km)
        out = NearbyBoard(
            online=profile.is_online,
            location=None,
            radius_km=cfg.rider_pickup_radius_km,
            restaurants=[],
            outside_range=0,
            nearest_outside_km=None,
        )
        if profile.latitude is None or profile.longitude is None:
            return out  # the app asks "where are you?" first
        here = point(profile.latitude, profile.longitude)
        out.location = GeoPoint(lat=float(profile.latitude), lng=float(profile.longitude))
        if not profile.is_online or profile.account_status is not RiderAccountStatus.ACTIVE:
            return out
        now = menu_repo.db_now(db)

        # 1. Finished trips nobody has accepted yet.
        accepted = exists().where(
            RiderAssignment.batch_id == DeliveryBatch.id, RiderAssignment.status == AssignmentStatus.ACCEPTED
        )
        trips = db.execute(
            select(DeliveryBatch, Restaurant)
            .join(Restaurant, Restaurant.id == DeliveryBatch.restaurant_id)
            .where(DeliveryBatch.status == BatchStatus.PENDING, ~accepted, Restaurant.latitude.is_not(None))
            .order_by(DeliveryBatch.deliver_by)
        ).all()
        # 2. Packed orders still waiting (up to the batching window) to be grouped.
        in_a_trip = exists().where(DeliveryBatchOrder.order_id == Order.id, DeliveryBatchOrder.released_at.is_(None))
        ready_at = (
            select(func.max(OrderStatusEvent.created_at))
            .where(OrderStatusEvent.order_id == Order.id, OrderStatusEvent.to_status == OrderStatus.READY)
            .scalar_subquery()
        )
        loose = db.execute(
            select(Order, Restaurant, ready_at)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                Order.status == OrderStatus.READY,
                Order.rider_id.is_(None),
                ~in_a_trip,
                Restaurant.latitude.is_not(None),
                Order.delivery_latitude.is_not(None),
            )
            .order_by(Order.created_at)
        ).all()

        km_to: dict[uuid.UUID, float] = {}
        outside: list[float] = []

        def near(restaurant: Restaurant) -> bool:
            if restaurant.id not in km_to:
                km_to[restaurant.id] = road_km(here, point(restaurant.latitude, restaurant.longitude), settings)
            return km_to[restaurant.id] <= radius

        trips_here = []
        for batch, restaurant in trips:
            if near(restaurant):
                trips_here.append((batch, restaurant))
            else:
                outside.append(km_to[restaurant.id])
        loose_here: dict[uuid.UUID, list] = defaultdict(list)
        restaurants: dict[uuid.UUID, Restaurant] = {}
        for order, restaurant, at in loose:
            restaurants[restaurant.id] = restaurant
            if near(restaurant):
                loose_here[restaurant.id].append((order, at or order.updated_at))
            else:
                outside.append(km_to[restaurant.id])
        out.outside_range = len(outside)
        out.nearest_outside_km = _km(min(outside)) if outside else None
        if not trips_here and not loose_here:
            return out

        # A handful of queries for the whole board, however many orders: no N+1.
        ids = [b.id for b, _ in trips_here]
        members = (
            db.execute(
                select(DeliveryBatchOrder.batch_id, Order.id, Order.distance_km)
                .join(Order, Order.id == DeliveryBatchOrder.order_id)
                .where(DeliveryBatchOrder.batch_id.in_(ids), DeliveryBatchOrder.released_at.is_(None))
            ).all()
            if ids
            else []
        )
        order_ids = [m.id for m in members] + [o.id for group in loose_here.values() for o, _ in group]
        items = dict(
            db.execute(
                select(OrderItem.order_id, func.sum(OrderItem.quantity))
                .where(OrderItem.order_id.in_(order_ids))
                .group_by(OrderItem.order_id)
            ).all()
        )
        offered_to_me = set(
            db.execute(
                select(RiderAssignment.batch_id).where(
                    RiderAssignment.batch_id.in_(ids),
                    RiderAssignment.rider_id == rider.id,
                    RiderAssignment.status == AssignmentStatus.OFFERED,
                    RiderAssignment.expires_at >= now,
                )
            ).scalars()
        )
        by_batch = defaultdict(list)
        for m in members:
            by_batch[m.batch_id].append(m)

        groups: dict[uuid.UUID, NearbyRestaurant] = {}

        def group_for(restaurant: Restaurant) -> NearbyRestaurant:
            return groups.setdefault(
                restaurant.id,
                NearbyRestaurant(
                    restaurant_id=restaurant.id,
                    name=restaurant.name,
                    address=restaurant.address,
                    latitude=restaurant.latitude,
                    longitude=restaurant.longitude,
                    distance_km=_km(km_to[restaurant.id]),
                    batches=[],
                    waiting=None,
                ),
            )

        def pay(distances) -> Decimal:
            return sum((rider_pay_for(d, settings) for d in distances), Decimal("0"))

        for batch, restaurant in trips_here:
            orders = by_batch.get(batch.id, [])
            if not orders:
                continue
            group_for(restaurant).batches.append(
                NearbyBatch(
                    batch_id=batch.id,
                    order_count=len(orders),
                    item_count=sum(int(items.get(o.id, 0)) for o in orders),
                    total_distance_km=sum((o.distance_km or Decimal("0") for o in orders), Decimal("0")),
                    rider_pay=pay(o.distance_km for o in orders),
                    deliver_by=batch.deliver_by,
                    fits_your_bag=len(orders) <= profile.max_orders,
                    offered_to_you=batch.id in offered_to_me,
                )
            )
        for restaurant_id, group in loose_here.items():
            orders = [o for o, _ in group]
            group_for(restaurants[restaurant_id]).waiting = NearbyWaiting(
                order_count=len(orders),
                item_count=sum(int(items.get(o.id, 0)) for o in orders),
                total_distance_km=sum((o.distance_km or Decimal("0") for o in orders), Decimal("0")),
                rider_pay=pay(o.distance_km for o in orders),
                ready_since=min(at for _, at in group),
            )
        out.restaurants = sorted(groups.values(), key=lambda g: g.distance_km)
        return out


def _can_take_here(db: Session, rider: User, profile: RiderProfile, restaurant: Restaurant, cfg, settings) -> None:
    """The checks every take makes first. 409 with a plain reason."""
    if profile.account_status is not RiderAccountStatus.ACTIVE:
        raise Conflict(NOT_ALLOWED_TO_WORK[profile.account_status])
    if not profile.is_online:
        raise Conflict("Go online to take deliveries")
    if profile.latitude is None or profile.longitude is None:
        raise Conflict("Choose where you are first")
    if _busy(db, rider):
        raise Conflict("Finish your current delivery first")
    km = road_km(point(profile.latitude, profile.longitude), point(restaurant.latitude, restaurant.longitude), settings)
    if km > float(cfg.rider_pickup_radius_km):
        raise Conflict(f"{restaurant.name} is {km:.1f} km away, outside your {cfg.rider_pickup_radius_km} km range")


def take_ready(db: Session, restaurant_id: uuid.UUID, rider: User, settings: Settings | None = None) -> None:
    """Take a restaurant's packed orders that haven't been grouped into a trip yet.

    1. Batch that restaurant's READY orders now (dispatcher.batch_now), sized to
       this rider's bag: the batching rules decide what goes together, before
       the rider accepts anything, exactly as for any other trip.
    2. Take the most urgent resulting trip that fits the bag, with take(): the
       same locks and first-come rules as taking any trip from the board."""
    settings = settings or get_settings()
    with transaction(db):
        restaurant = db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise NotFound("Restaurant not found")
        profile = profile_for(db, rider)
        _can_take_here(db, rider, profile, restaurant, get_config(db), settings)
        bag = profile.max_orders
    dispatcher.batch_now(db, restaurant_id, bag, settings)

    accepted = exists().where(
        RiderAssignment.batch_id == DeliveryBatch.id, RiderAssignment.status == AssignmentStatus.ACCEPTED
    )
    size = (
        select(func.count())
        .where(DeliveryBatchOrder.batch_id == DeliveryBatch.id, DeliveryBatchOrder.released_at.is_(None))
        .scalar_subquery()
    )
    with transaction(db):
        candidates = list(
            db.execute(
                select(DeliveryBatch.id)
                .where(
                    DeliveryBatch.restaurant_id == restaurant_id,
                    DeliveryBatch.status == BatchStatus.PENDING,
                    ~accepted,
                    size <= bag,
                )
                .order_by(DeliveryBatch.deliver_by)
            ).scalars()
        )
    for batch_id in candidates:
        try:
            take(db, batch_id, rider, settings)
            return
        except Conflict as exc:
            if "just taken" not in str(exc):
                raise  # not a race: a reason the rider should see
    with transaction(db):
        too_big = db.execute(
            select(func.min(size)).where(
                DeliveryBatch.restaurant_id == restaurant_id, DeliveryBatch.status == BatchStatus.PENDING, ~accepted
            )
        ).scalar_one_or_none()
    if too_big:
        # Already grouped (by an earlier pass) into trips bigger than this bag.
        raise Conflict(f"These orders are already grouped into a trip of {too_big}; your bag takes {bag}")
    raise Conflict("Another rider has just taken these orders")


def take(db: Session, batch_id: uuid.UUID, rider: User, settings: Settings | None = None) -> None:
    """The rider takes a batch from the board. 409 with a plain reason if they can't."""
    settings = settings or get_settings()
    with transaction(db):
        now = menu_repo.db_now(db)
        cfg = get_config(db)
        profile: RiderProfile = profile_for(db, rider, lock=True)
        batch = db.get(DeliveryBatch, batch_id)
        if batch is None:
            raise NotFound("Delivery not found")
        _can_take_here(db, rider, profile, db.get(Restaurant, batch.restaurant_id), cfg, settings)

        # Lock order: every offer row this take will touch, then the batch row,
        # the order accept() uses (its offer row, then the batch). The offer rows
        # are locked in ONE statement, in id order: this batch's offers (anyone's,
        # this rider's included) and this rider's offer for another batch. Two
        # takers then queue on the same rows in the same order instead of each
        # holding one row the other needs (a deadlock CI caught: one rider had
        # locked the batch and wanted its own offer row, which another taker had
        # already locked while expiring it).
        db.execute(
            select(RiderAssignment.id)
            .where(
                RiderAssignment.status == AssignmentStatus.OFFERED,
                (RiderAssignment.batch_id == batch_id) | (RiderAssignment.rider_id == rider.id),
            )
            .order_by(RiderAssignment.id)
            .with_for_update()
        ).all()
        db.execute(
            update(RiderAssignment)
            .where(
                RiderAssignment.batch_id == batch_id,
                RiderAssignment.status == AssignmentStatus.OFFERED,
                RiderAssignment.rider_id != rider.id,
            )
            .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason=TAKEN)
        )
        # This rider's own open offer for a DIFFERENT batch lapses: one live assignment per rider.
        db.execute(
            update(RiderAssignment)
            .where(
                RiderAssignment.rider_id == rider.id,
                RiderAssignment.status == AssignmentStatus.OFFERED,
                RiderAssignment.batch_id != batch_id,
            )
            .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason="Took another delivery from the board")
        )
        batch = db.execute(
            select(DeliveryBatch)
            .where(DeliveryBatch.id == batch_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if batch.status is not BatchStatus.PENDING:
            raise Conflict("Another rider has just taken this one")
        size = db.execute(
            select(func.count()).where(
                DeliveryBatchOrder.batch_id == batch_id, DeliveryBatchOrder.released_at.is_(None)
            )
        ).scalar_one()
        if size > profile.max_orders:
            raise Conflict(f"This trip has {size} orders; your bag takes {profile.max_orders}")

        own = db.execute(
            select(RiderAssignment).where(
                RiderAssignment.batch_id == batch_id,
                RiderAssignment.rider_id == rider.id,
                RiderAssignment.status == AssignmentStatus.OFFERED,
            )
        ).scalar_one_or_none()
        try:
            with db.begin_nested():
                if own is not None:  # it was offered to them too: that offer is the one accepted
                    own.status, own.accepted_at, own.responded_at = AssignmentStatus.ACCEPTED, now, now
                else:
                    db.add(
                        RiderAssignment(
                            rider_id=rider.id,
                            batch_id=batch_id,
                            status=AssignmentStatus.ACCEPTED,
                            offered_at=now,
                            expires_at=now,
                            accepted_at=now,
                            responded_at=now,
                            reason="Taken from the nearby board",
                        )
                    )
                db.flush()
        except IntegrityError as exc:
            raise Conflict("Another rider has just taken this one") from exc
        orders = _hand_over(db, batch, rider, now, settings)
    log_event(log, logging.INFO, "batch taken from the board", batch_id=batch_id, orders=len(orders))
    kick(db)  # anyone whose offer just lapsed is free for the next batch
