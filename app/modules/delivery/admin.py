"""Operations settings. QuickServe has no admin screens, so these are API
endpoints (admins only): call them from /docs, curl or a script.

The internal numbers (kitchen limits, bookings, rider capacity) are visible
ONLY here. Customer endpoints never include them.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import NotFound, Unprocessable
from app.database.session import transaction
from app.modules.delivery import capacity
from app.modules.delivery.availability import invalidate
from app.modules.delivery.config import business_tz, get_config
from app.modules.delivery.model import DispatchConfig, RestaurantSlotCapacity, RiderProfile
from app.modules.delivery.riders import profile_for
from app.modules.delivery.schema import DispatchConfigIn, RiderProfileIn, SlotCapacityIn, SlotCapacityOut
from app.modules.delivery.slots import slot_containing, slots_between
from app.modules.menu import repository as menu_repo
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User


def update_config(db: Session, body: DispatchConfigIn) -> DispatchConfig:
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "slot_minutes" in changes and changes["slot_minutes"] not in (15, 20, 30, 60):
        raise Unprocessable("slot_minutes must be 15, 20, 30 or 60")
    with transaction(db):
        cfg = get_config(db)
        for key, value in changes.items():
            setattr(cfg, key, value)
        if not 0 <= cfg.service_start_minute < cfg.service_end_minute <= 1440:
            raise Unprocessable("Service hours must start before they end")
        invalidate(db)
    return cfg


def _restaurant(db: Session, restaurant_id: uuid.UUID) -> Restaurant:
    r = db.get(Restaurant, restaurant_id)
    if r is None:
        raise NotFound("Restaurant not found")
    return r


def set_restaurant_capacity(db: Session, restaurant_id: uuid.UUID, per_slot: int | None) -> Restaurant:
    """A restaurant's default orders per slot. Future slots that already have a
    counter follow it too, unless an admin set that slot by hand. A limit below
    what's already booked keeps the bookings (it becomes "full")."""
    with transaction(db):
        restaurant = _restaurant(db, restaurant_id)
        restaurant.kitchen_capacity_per_slot = per_slot
        new_max = capacity.default_capacity(restaurant, get_config(db))
        db.execute(
            update(RestaurantSlotCapacity)
            .where(
                RestaurantSlotCapacity.restaurant_id == restaurant_id,
                RestaurantSlotCapacity.is_override.is_(False),
                RestaurantSlotCapacity.slot_start >= func.now(),
            )
            .values(max_orders=func.greatest(new_max, RestaurantSlotCapacity.booked_orders))
        )
        invalidate(db)
    return restaurant


def _check_slot_start(db: Session, slot_start: datetime) -> None:
    if slot_start.tzinfo is None:
        raise Unprocessable("slot_start needs a time zone")
    cfg, tz = get_config(db), business_tz()
    slot = slot_containing(slot_start, cfg, tz)
    if slot is None or slot.start != slot_start:
        raise Unprocessable("That isn't the start of a delivery slot")


def set_slot(db: Session, restaurant_id: uuid.UUID, slot_start: datetime, body: SlotCapacityIn) -> SlotCapacityOut:
    """One slot by hand: a different limit (a big catering order, short staff) or closed."""
    _check_slot_start(db, slot_start)
    with transaction(db):
        restaurant = _restaurant(db, restaurant_id)
        cfg = get_config(db)
        capacity.ensure_row(db, restaurant, slot_start, cfg)
        row = db.execute(
            select(RestaurantSlotCapacity)
            .where(
                RestaurantSlotCapacity.restaurant_id == restaurant_id, RestaurantSlotCapacity.slot_start == slot_start
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if body.max_orders is not None:
            # Never below what's booked: those customers keep their slot.
            row.max_orders = max(body.max_orders, row.booked_orders)
            row.is_override = True
        if body.is_closed is not None:
            row.is_closed = body.is_closed
        invalidate(db)
        return _slot_out(row, cfg)


def _slot_out(row: RestaurantSlotCapacity, cfg) -> SlotCapacityOut:
    start = row.slot_start
    end = start + timedelta(minutes=cfg.slot_minutes)
    tz = business_tz()
    fmt = lambda t: t.astimezone(tz).strftime("%I:%M %p").lstrip("0")  # noqa: E731
    return SlotCapacityOut(
        slot_start=start,
        slot_end=end,
        label=f"{fmt(start)} - {fmt(end)}",
        max_orders=row.max_orders,
        booked_orders=row.booked_orders,
        is_closed=row.is_closed,
        is_override=row.is_override,
    )


def list_slots(db: Session, restaurant_id: uuid.UUID) -> list[SlotCapacityOut]:
    """Internal: each upcoming slot's limit and bookings (slots nobody has booked show the default)."""
    restaurant = _restaurant(db, restaurant_id)
    cfg, tz = get_config(db), business_tz(get_settings())
    now = menu_repo.db_now(db)
    first = slot_containing(now, cfg, tz)
    if first is None:
        return []
    slots = slots_between(first, now + timedelta(minutes=cfg.booking_horizon_minutes), cfg, tz)
    rows = {
        r.slot_start: r
        for r in db.execute(
            select(RestaurantSlotCapacity).where(
                RestaurantSlotCapacity.restaurant_id == restaurant_id,
                RestaurantSlotCapacity.slot_start.in_([s.start for s in slots]),
            )
        ).scalars()
    }
    default = capacity.default_capacity(restaurant, cfg)
    out = []
    for s in slots:
        row = rows.get(s.start) or RestaurantSlotCapacity(
            slot_start=s.start, max_orders=default, booked_orders=0, is_closed=False, is_override=False
        )
        out.append(_slot_out(row, cfg))
    return out


def set_rider(db: Session, rider_id: uuid.UUID, body: RiderProfileIn) -> RiderProfile:
    """Rider eligibility and capacity: the vehicle, and how many orders fit in their bag."""
    with transaction(db):
        user = db.get(User, rider_id)
        if user is None or user.role is not Role.RIDER:
            raise NotFound("Rider not found")
        profile = profile_for(db, user, lock=True)
        if body.vehicle is not None:
            profile.vehicle = body.vehicle
        if body.max_orders is not None:
            profile.max_orders = body.max_orders
        invalidate(db)
    return profile
