"""The two rider actions the Rider Operations assistant can ask for, and the
rules for each. Deterministic, no SDK import.

    action          possible when                      does (existing code)
    reassign_trip   the rider holds a trip, and all    dispatcher.take_back: the trip goes
                    of its food is still READY at      back to dispatch, offered to the
                    the restaurant                     next rider, never this one again
    suspend_rider   the rider's account is ACTIVE      rider_accounts.change_status(SUSPEND):
                                                       no new offers; a trip in hand is
                                                       finished (the food still needs delivering)

The assistant never does either on its own. Each one pauses the run, shows
the admin a sentence written here from real data (never by the model), and
runs only after that admin confirms, through the same functions as the
Riders and Live tracking pages, re-checking the rule at that moment. Alerts
and stale GPS are never reason enough by themselves; the agent is told so,
and nothing here acts on an alert.

Why the requesting admin confirms (not a second admin): the assistant acts
with the admin's own authority, which already includes these actions on the
Riders page. The confirmation makes sure the action is the one the admin
meant, with the rider and reason they can see, and records who approved it.
"""

import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import Conflict, NotFound
from app.core.logging import log_event
from app.modules.ai.model import AIApproval
from app.modules.delivery import dispatcher, rider_accounts
from app.modules.delivery.model import (
    AssignmentStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.rider_admin_schema import StatusAction
from app.modules.orders.model import Order, OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.ai")

REASSIGN = "reassign_trip"
SUSPEND = "suspend_rider"
ACTIONS = (REASSIGN, SUSPEND)

_CODE = re.compile(r"(?i)^\s*qsr[\s-]?(\d{3,})\s*$")


class BadReference(ValueError):
    """Not a rider code (QSR-1001) or a rider id."""


def find(db: Session, ref: str) -> tuple[User, RiderProfile]:
    """A rider by their code (QSR-1001, any case) or user id. NotFound otherwise."""
    m = _CODE.match(ref or "")
    if m:
        where = RiderProfile.rider_code == f"QSR-{m.group(1)}"
    else:
        try:
            where = RiderProfile.user_id == uuid.UUID(str(ref).strip())
        except ValueError:
            raise BadReference(f"'{ref}' isn't a rider code like QSR-1001. Use find_riders to look it up.") from None
    row = db.execute(
        select(User, RiderProfile)
        .join(RiderProfile, RiderProfile.user_id == User.id)
        .where(where, User.role == Role.RIDER)
    ).first()
    if row is None:
        raise NotFound("Rider not found")
    return row[0], row[1]


def label(user: User, profile: RiderProfile) -> str:
    return f"{user.name} ({profile.rider_code})"


def _trip(db: Session, rider_id: uuid.UUID) -> tuple[str, list[Order]] | None:
    """The trip this rider holds: the restaurant's name and its orders."""
    batch_id = db.execute(
        select(RiderAssignment.batch_id).where(
            RiderAssignment.rider_id == rider_id, RiderAssignment.status == AssignmentStatus.ACCEPTED
        )
    ).scalar_one_or_none()
    if batch_id is None:
        return None
    restaurant = db.execute(
        select(Restaurant.name)
        .join(DeliveryBatch, DeliveryBatch.restaurant_id == Restaurant.id)
        .where(DeliveryBatch.id == batch_id)
    ).scalar_one()
    orders = list(
        db.execute(
            select(Order)
            .join(DeliveryBatchOrder, DeliveryBatchOrder.order_id == Order.id)
            .where(DeliveryBatchOrder.batch_id == batch_id, DeliveryBatchOrder.released_at.is_(None))
        ).scalars()
    )
    return restaurant, orders


def why_not(db: Session, action: str, user: User, profile: RiderProfile) -> str | None:
    """None if the action is possible right now, else the reason it isn't."""
    if action == SUSPEND:
        if profile.account_status is RiderAccountStatus.ACTIVE:
            return None
        return f"{label(user, profile)} can't be suspended: their account is {profile.account_status.value.replace('_', ' ').lower()}."
    trip = _trip(db, user.id)
    if trip is None:
        return f"{label(user, profile)} has no trip in hand, so there's nothing to reassign."
    if any(o.status is not OrderStatus.READY for o in trip[1]):
        return (
            f"{label(user, profile)} has already picked up the food from {trip[0]}, so the trip can't be moved; "
            "it has to be delivered."
        )
    return None


def describe(db: Session, action: str, user: User, profile: RiderProfile, reason: str) -> str:
    """The sentence the admin confirms. Written here from the database, never by the model."""
    who = label(user, profile)
    if action == SUSPEND:
        carrying = _trip(db, user.id) is not None
        return (
            f"Suspend {who}? They won't get new delivery offers until an admin reactivates them"
            + (", and they'll finish the trip they're on" if carrying else "")
            + f'. Reason recorded: "{reason}"'
        )
    restaurant, orders = _trip(db, user.id) or ("the restaurant", [])
    n = len(orders)
    return (
        f"Take the trip from {restaurant} ({n} order{'s' if n != 1 else ''}, food still at the restaurant) "
        f"away from {who} and offer it to another rider? {user.name} won't be offered it again. "
        f'Reason recorded: "{reason}"'
    )


def carry_out(db: Session, action: str, rider_id: uuid.UUID, admin: User, reason: str) -> dict:
    """Run an action the admin confirmed. The rule is checked again inside the
    service function, under its locks: the rider may have picked up the food,
    or been suspended by someone else, since the admin was asked."""
    why = f"{reason} (via the AI assistant)"  # the history says how it was done, and who confirmed it
    if action == SUSPEND:
        detail = rider_accounts.change_status(db, rider_id, StatusAction.SUSPEND, why[:300], admin)
        log_event(log, logging.INFO, "ai rider action", action=action, rider_id=rider_id, admin_id=admin.id)
        return {
            "outcome": "suspended",
            "rider": f"{detail.name} ({detail.rider_code})",
            "on_delivery": detail.on_delivery,
            "message": "Suspended. They get no new offers"
            + ("; they'll finish the trip they're on." if detail.on_delivery else ".")
            + " An admin can reactivate them on the Riders page.",
        }
    if action == REASSIGN:
        taken = dispatcher.take_back(db, rider_id, admin, why)
        log_event(log, logging.INFO, "ai rider action", action=action, rider_id=rider_id, admin_id=admin.id)
        return {
            "outcome": "reassigned",
            "restaurant": taken.restaurant,
            "orders": taken.orders,
            "message": "Taken back. Dispatch is offering the trip to the next free rider.",
        }
    raise Conflict("Unknown action")


def history(db: Session, limit: int = 50) -> list[tuple[AIApproval, str]]:
    """Rider actions asked for through the assistant, newest first, with who asked."""
    return list(
        db.execute(
            select(AIApproval, User.name)
            .join(User, User.id == AIApproval.requested_by)
            .where(AIApproval.kind == "confirmation", AIApproval.action.in_(ACTIONS))
            .order_by(AIApproval.created_at.desc())
            .limit(limit)
        ).all()
    )
