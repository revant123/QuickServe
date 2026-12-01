"""A simulated rider fleet for the live demo: riders near every restaurant who
stay online, take offers and deliver, with nobody holding a phone.

Why: on a demo site nobody is riding. Without online riders every delivery
slot is NOT AVAILABLE (the rider check is the platform's first rule), and an
order the kitchen marks READY would wait forever for someone to accept it.

Off unless DEMO_FLEET=true. The fleet goes through the SAME code as a real
rider: the dispatcher offers it batches, it accepts with dispatcher.accept(),
and it moves orders with change_status(), so every rule (one batch per rider,
the delivery code, the state machine) still applies. Only the human is faked.

Each worker pass (every 15 s):
  1. heartbeat: every fleet rider is online and "seen now"
  2. accept offers that have waited ACCEPT_AFTER (a person takes a moment, and
     a real rider nearby gets the chance to take the batch from the board first)
  3. pick up READY orders once the ride to the restaurant would have taken place
  4. deliver once the ride to the customer would have taken place, giving the
     customer's code as a real rider would after asking at the door
While carrying, each fleet rider also leaves a SIMULATED location point every
pass, moving in a straight line (restaurant, then the door) at the pace of the
timings above, so the admin's live map has something real to draw. They are
labelled SIMULATED everywhere and never count as GPS for alerts. Their home
location (the profile) never changes: after each delivery a rider is treated
as back at their home restaurant, ready for the next one.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery import dispatcher, tracking
from app.modules.delivery.fleet_ids import FLEET_DOMAIN, fleet_users, is_fleet  # noqa: F401 (re-exported)
from app.modules.delivery.model import (
    AssignmentStatus,
    LocationSource,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.menu import repository as menu_repo
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.orders.schema import GeoPoint
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import User

log = logging.getLogger("quickserve.demo_fleet")

# Long enough for a person on the "Orders near you" board to see the batch and
# take it first; short of the 45 s offer timeout so the fleet still answers.
ACCEPT_AFTER = timedelta(seconds=35)
RIDE_TO_RESTAURANT = timedelta(minutes=2)
MIN_RIDE_TO_CUSTOMER = timedelta(minutes=2)
SPEED_KMPH = 20


@dataclass
class FleetReport:
    online: int = 0
    accepted: int = 0
    picked_up: int = 0
    delivered: int = 0


_fleet_users = fleet_users


def _since(db: Session, order_id, status: OrderStatus) -> datetime | None:
    return db.execute(
        select(func.max(OrderStatusEvent.created_at)).where(
            OrderStatusEvent.order_id == order_id, OrderStatusEvent.to_status == status
        )
    ).scalar_one()


def _between(a: tuple[float, float], b: tuple[float, float], done: float) -> GeoPoint:
    done = max(0.0, min(1.0, done))
    return GeoPoint(lat=a[0] + (b[0] - a[0]) * done, lng=a[1] + (b[1] - a[1]) * done)


def where_now(db: Session, profile: RiderProfile, order: Order, restaurant: Restaurant, now: datetime) -> GeoPoint:
    """Where a fleet rider carrying this order would be, at the pace tick() uses."""
    home = (float(profile.latitude or restaurant.latitude), float(profile.longitude or restaurant.longitude))
    shop = (float(restaurant.latitude), float(restaurant.longitude))
    if order.status is OrderStatus.READY:
        if order.rider_assigned_at is None:
            return _between(home, shop, 0)
        return _between(home, shop, (now - order.rider_assigned_at) / RIDE_TO_RESTAURANT)
    door = (float(order.delivery_latitude), float(order.delivery_longitude))
    picked = _since(db, order.id, OrderStatus.OUT_FOR_DELIVERY)
    ride = max(timedelta(minutes=float(order.distance_km or 0) / SPEED_KMPH * 60), MIN_RIDE_TO_CUSTOMER)
    return _between(shop, door, (now - picked) / ride if picked else 0)


def _leave_points(db: Session, carrying: list[tuple[Order, User]], now: datetime) -> None:
    """One SIMULATED point per carrying fleet rider (their first unfinished order)."""
    seen = set()
    for order, rider in carrying:
        if rider.id in seen or order.delivery_latitude is None:
            continue
        seen.add(rider.id)
        profile = db.get(RiderProfile, rider.id)
        restaurant = db.get(Restaurant, order.restaurant_id)
        if profile is None or restaurant is None:
            continue
        tracking.record(
            db, profile, where_now(db, profile, order, restaurant, now), LocationSource.SIMULATED, None, now
        )


def tick(db: Session) -> FleetReport:
    report = FleetReport()
    with transaction(db):
        now = menu_repo.db_now(db)
        report.online = len(
            db.execute(
                update(RiderProfile)
                # A fleet rider an admin suspended stays off the road, like anyone else.
                .where(
                    RiderProfile.user_id.in_(_fleet_users()), RiderProfile.account_status == RiderAccountStatus.ACTIVE
                )
                .values(is_online=True, last_seen_at=now)
                .returning(RiderProfile.user_id)
            ).all()
        )
        offers = db.execute(
            select(RiderAssignment.id, User)
            .join(User, User.id == RiderAssignment.rider_id)
            .where(
                RiderAssignment.status == AssignmentStatus.OFFERED,
                RiderAssignment.rider_id.in_(_fleet_users()),
                RiderAssignment.offered_at <= now - ACCEPT_AFTER,
            )
        ).all()
        carrying = db.execute(
            select(Order, User)
            .join(User, User.id == Order.rider_id)
            .where(
                Order.rider_id.in_(_fleet_users()),
                Order.status.in_((OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY)),
            )
            .order_by(Order.rider_id, Order.status.desc(), Order.created_at)
            .execution_options(populate_existing=True)  # fresh values, not a stale cached object
        ).all()
        _leave_points(db, carrying, now)

    from app.modules.orders.service import change_status  # orders imports delivery; avoid a cycle

    for assignment_id, rider in offers:
        try:
            dispatcher.accept(db, assignment_id, rider)
            report.accepted += 1
        except DomainError:
            pass  # expired or taken meanwhile: the next pass sees the new state

    for order, rider in carrying:
        try:
            if order.status is OrderStatus.READY:
                if order.rider_assigned_at and order.rider_assigned_at <= now - RIDE_TO_RESTAURANT:
                    change_status(db, order.id, OrderStatus.OUT_FOR_DELIVERY, rider)
                    report.picked_up += 1
            else:
                picked = _since(db, order.id, OrderStatus.OUT_FOR_DELIVERY)
                ride = timedelta(minutes=float(order.distance_km or 0) / SPEED_KMPH * 60)
                if picked and picked <= now - max(ride, MIN_RIDE_TO_CUSTOMER):
                    change_status(db, order.id, OrderStatus.DELIVERED, rider, delivery_code=order.delivery_code)
                    report.delivered += 1
        except DomainError as exc:
            log_event(log, logging.WARNING, "fleet rider could not move an order", order_id=order.id, error=str(exc))

    if report.accepted or report.picked_up or report.delivered:
        log_event(
            log,
            logging.INFO,
            "demo fleet pass",
            accepted=report.accepted,
            picked_up=report.picked_up,
            delivered=report.delivered,
        )
    return report
