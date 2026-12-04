"""What the Store Manager assistant can change, and who says yes. Deterministic,
no SDK import.

The rule: the assistant never gives anyone more power than they have by hand.

    action             who may do it by hand    through the assistant
    pause_orders /     the store's owner         the owner confirms in the chat;
    resume_orders      (the partner app's         runs restaurants.set_open
                       "accepting orders" switch)
    item_unavailable / the store's owner         the owner confirms; runs
    item_available     (the menu's switch)        menu.set_availability
    kitchen_capacity   admins only               an owner's confirmed request goes
                                                  to an admin (Requests page), who
                                                  decides; an admin confirms and it
                                                  runs delivery.set_restaurant_capacity

Every summary the person confirms is written here from the database. The
change itself runs through the same function the app uses, which checks again
that this person may manage this store.
"""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import Forbidden, NotFound
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.ai.model import AIApproval
from app.modules.ai.requests import ADMIN_APPROVAL_HOURS, KITCHEN_CAPACITY
from app.modules.delivery import admin as delivery_admin
from app.modules.delivery import capacity
from app.modules.delivery.config import get_config
from app.modules.menu import service as menu
from app.modules.menu.model import MenuItem
from app.modules.menu.repository import db_now
from app.modules.menu.schema import AvailabilityUpdate
from app.modules.restaurants import service as restaurants
from app.modules.restaurants.model import Restaurant
from app.modules.stores import access
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.ai")

PAUSE, RESUME = "pause_orders", "resume_orders"
ITEM_OFF, ITEM_ON = "item_unavailable", "item_available"
OWNER_ACTIONS = (PAUSE, RESUME, ITEM_OFF, ITEM_ON)
MAX_PER_SLOT = 500


def store(db: Session, user: User, store_id: uuid.UUID) -> Restaurant:
    """The store, if this person may manage it (admins: any; owners: their own,
    with an ACTIVE account). Someone else's store looks like a missing one."""
    if user.role is Role.STORE_OWNER:
        access.ensure_active_owner(db, user)  # a suspended owner is told why
    try:
        return restaurants.ensure_can_manage(db, store_id, user)
    except Forbidden:
        raise NotFound("Store not found") from None


def item(db: Session, user: User, menu_item_id: uuid.UUID) -> tuple[MenuItem, Restaurant]:
    found = db.get(MenuItem, menu_item_id)
    if found is None:
        raise NotFound("Menu item not found")
    return found, store(db, user, found.restaurant_id)


# ---------- is it possible, and what will happen ----------


def why_not_open(place: Restaurant, open_: bool) -> str | None:
    if place.is_open == open_:
        return f"{place.name} is already {'taking orders' if open_ else 'paused'}."
    return None


def why_not_item(found: MenuItem, available: bool) -> str | None:
    if found.is_available == available and found.unavailable_until is None:
        return f"{found.name} is already {'available' if available else 'switched off'}."
    return None


def current_capacity(db: Session, place: Restaurant) -> int:
    return capacity.default_capacity(place, get_config(db))


def why_not_capacity(db: Session, place: Restaurant, per_slot: int) -> str | None:
    if not 1 <= per_slot <= MAX_PER_SLOT:
        return f"The kitchen limit must be between 1 and {MAX_PER_SLOT} orders per slot."
    if per_slot == current_capacity(db, place):
        return f"{place.name}'s kitchen limit is already {per_slot} orders per slot."
    return None


def describe_open(place: Restaurant, open_: bool) -> str:
    if open_:
        return f"Start taking new orders at {place.name} again? It shows up in search straight away."
    return (
        f"Pause new orders at {place.name}? It drops out of search until you switch it back on. "
        "Orders already placed carry on."
    )


def describe_item(found: MenuItem, place: Restaurant, available: bool) -> str:
    if available:
        return f"Switch {found.name} at {place.name} back on? Customers can order it again."
    return f"Switch off {found.name} at {place.name}? Customers can't order it until you switch it back on."


def describe_capacity(db: Session, user: User, place: Restaurant, per_slot: int, reason: str) -> str:
    now = current_capacity(db, place)
    if user.role is Role.ADMIN:
        return f"Set {place.name}'s kitchen limit to {per_slot} orders per slot (now {now})?"
    return (
        f"Ask QuickServe to change {place.name}'s kitchen limit from {now} to {per_slot} orders per slot? "
        f'An admin decides, and you\'ll get a notification. Reason: "{reason}"'
    )


# ---------- doing it (after the person's yes) ----------


def set_open(db: Session, user: User, place: Restaurant, open_: bool) -> dict:
    restaurants.set_open(db, place.id, open_, user)
    log_event(log, logging.INFO, "ai store action", action=RESUME if open_ else PAUSE, store_id=place.id, by=user.id)
    return {
        "outcome": "resumed" if open_ else "paused",
        "message": f"{place.name} is taking orders again." if open_ else f"New orders at {place.name} are paused.",
    }


def set_item(db: Session, user: User, found: MenuItem, available: bool) -> dict:
    menu.set_availability(db, found.id, AvailabilityUpdate(is_available=available), user)
    log_event(log, logging.INFO, "ai store action", action=ITEM_ON if available else ITEM_OFF, item_id=found.id)
    return {
        "outcome": "available" if available else "unavailable",
        "message": f"{found.name} is back on the menu." if available else f"{found.name} is switched off.",
    }


def capacity_change(
    db: Session,
    user: User,
    place: Restaurant,
    per_slot: int,
    reason: str,
    conversation_id: uuid.UUID | None,
    agent: str,
) -> dict:
    """An admin: set it now. A store owner: a request for an admin (one pending
    per store; asking again returns it)."""
    if user.role is Role.ADMIN:
        delivery_admin.set_restaurant_capacity(db, place.id, per_slot)
        return {"outcome": "changed", "message": f"{place.name}'s kitchen limit is now {per_slot} orders per slot."}
    with transaction(db):
        existing = db.execute(
            select(AIApproval)
            .where(
                AIApproval.kind == "admin",
                AIApproval.status == "PENDING",
                AIApproval.action == KITCHEN_CAPACITY,
                AIApproval.entity_id == place.id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if existing is not None:
            return {
                "outcome": "already_requested",
                "request_id": str(existing.id),
                "message": "There's already a request for this store waiting for an admin.",
            }
        approval = AIApproval(
            kind="admin",
            action=KITCHEN_CAPACITY,
            summary=f"Change {place.name}'s kitchen limit from {current_capacity(db, place)} to {per_slot} "
            "orders per slot, at the store owner's request",
            requested_by=user.id,
            requesting_agent=agent,
            conversation_id=conversation_id,
            entity_type="restaurant",
            entity_id=place.id,
            arguments={"per_slot": per_slot},
            reason=reason[:300] or None,
            expires_at=db_now(db) + timedelta(hours=ADMIN_APPROVAL_HOURS),
        )
        db.add(approval)
        db.flush()
        request_id = approval.id
    log_event(log, logging.INFO, "ai approval requested", action=KITCHEN_CAPACITY, store_id=place.id, agent=agent)
    return {
        "outcome": "sent_to_admin",
        "request_id": str(request_id),
        "message": "Sent to QuickServe. You'll get a notification when an admin decides.",
    }
