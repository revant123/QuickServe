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
The fleet's locations never change: after each delivery a rider is treated as
back at their home restaurant, ready for the next one.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery import dispatcher
from app.modules.delivery.fleet_ids import FLEET_DOMAIN, fleet_users, is_fleet  # noqa: F401 (re-exported)
from app.modules.delivery.model import AssignmentStatus, RiderAccountStatus, RiderAssignment, RiderProfile
from app.modules.menu import repository as menu_repo
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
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
            .execution_options(populate_existing=True)  # fresh values, not a stale cached object
        ).all()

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
