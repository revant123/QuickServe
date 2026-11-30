"""The rider's "orders near you" board, and taking a batch from it.

Push offers (dispatcher._make_offers) send one batch to one rider. The board
is the pull side: a rider says where they are, sees every batch waiting at
restaurants within their pickup radius, grouped by restaurant, and takes one.

What the board shows is ALREADY BATCHED. A batch appears only after the
dispatcher has finalized it (greedy insertion, the batching window, the
delivery promises): the orders in it, their stop order and the deadline are
fixed before any rider sees it. Taking a batch never changes what's in it.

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
from app.modules.delivery.config import get_config, road_km
from app.modules.delivery.dispatcher import TAKEN, _hand_over, kick
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.riders import profile_for
from app.modules.delivery.schema import NearbyBatch, NearbyBoard, NearbyRestaurant
from app.modules.delivery.supply import point
from app.modules.menu import repository as menu_repo
from app.modules.orders.dispatch import ACTIVE, rider_pay_for
from app.modules.orders.model import Order, OrderItem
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
        empty = NearbyBoard(
            online=profile.is_online, location=None, radius_km=cfg.rider_pickup_radius_km, restaurants=[]
        )
        if profile.latitude is None or profile.longitude is None:
            return empty  # the app asks "where are you?" first
        here = point(profile.latitude, profile.longitude)
        empty.location = GeoPoint(lat=float(profile.latitude), lng=float(profile.longitude))
        if not profile.is_online:
            return empty
        now = menu_repo.db_now(db)

        accepted = exists().where(
            RiderAssignment.batch_id == DeliveryBatch.id, RiderAssignment.status == AssignmentStatus.ACCEPTED
        )
        rows = db.execute(
            select(DeliveryBatch, Restaurant)
            .join(Restaurant, Restaurant.id == DeliveryBatch.restaurant_id)
            .where(DeliveryBatch.status == BatchStatus.PENDING, ~accepted, Restaurant.latitude.is_not(None))
            .order_by(DeliveryBatch.deliver_by)
        ).all()
        in_range = []
        for batch, restaurant in rows:
            km = road_km(here, point(restaurant.latitude, restaurant.longitude), settings)
            if km <= radius:
                in_range.append((batch, restaurant, km))
        if not in_range:
            return empty

        # Three queries for the whole board, however many batches: no N+1.
        ids = [b.id for b, _, _ in in_range]
        members = db.execute(
            select(DeliveryBatchOrder.batch_id, Order.id, Order.distance_km)
            .join(Order, Order.id == DeliveryBatchOrder.order_id)
            .where(DeliveryBatchOrder.batch_id.in_(ids), DeliveryBatchOrder.released_at.is_(None))
        ).all()
        items = dict(
            db.execute(
                select(OrderItem.order_id, func.sum(OrderItem.quantity))
                .where(OrderItem.order_id.in_([m.id for m in members]))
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
        for batch, restaurant, km in in_range:
            orders = by_batch.get(batch.id, [])
            if not orders:
                continue
            group = groups.setdefault(
                restaurant.id,
                NearbyRestaurant(
                    restaurant_id=restaurant.id,
                    name=restaurant.name,
                    address=restaurant.address,
                    latitude=restaurant.latitude,
                    longitude=restaurant.longitude,
                    distance_km=_km(km),
                    batches=[],
                ),
            )
            group.batches.append(
                NearbyBatch(
                    batch_id=batch.id,
                    order_count=len(orders),
                    item_count=sum(int(items.get(o.id, 0)) for o in orders),
                    total_distance_km=sum((o.distance_km or Decimal("0") for o in orders), Decimal("0")),
                    rider_pay=sum((rider_pay_for(o.distance_km, settings) for o in orders), Decimal("0")),
                    deliver_by=batch.deliver_by,
                    fits_your_bag=len(orders) <= profile.max_orders,
                    offered_to_you=batch.id in offered_to_me,
                )
            )
        empty.restaurants = sorted(groups.values(), key=lambda g: g.distance_km)
        return empty


def take(db: Session, batch_id: uuid.UUID, rider: User, settings: Settings | None = None) -> None:
    """The rider takes a batch from the board. 409 with a plain reason if they can't."""
    settings = settings or get_settings()
    with transaction(db):
        now = menu_repo.db_now(db)
        cfg = get_config(db)
        profile: RiderProfile = profile_for(db, rider, lock=True)
        if not profile.is_online:
            raise Conflict("Go online to take deliveries")
        if profile.latitude is None or profile.longitude is None:
            raise Conflict("Choose where you are first")
        if _busy(db, rider):
            raise Conflict("Finish your current delivery first")
        batch = db.get(DeliveryBatch, batch_id)
        if batch is None:
            raise NotFound("Delivery not found")
        restaurant = db.get(Restaurant, batch.restaurant_id)
        km = road_km(
            point(profile.latitude, profile.longitude), point(restaurant.latitude, restaurant.longitude), settings
        )
        if km > float(cfg.rider_pickup_radius_km):
            raise Conflict(f"{restaurant.name} is {km:.1f} km away, outside your {cfg.rider_pickup_radius_km} km range")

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
