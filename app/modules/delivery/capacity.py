"""Kitchen capacity: how many orders one restaurant takes for one delivery slot.

Booking is one conditional UPDATE, the same pattern as stock (Phase 1):

    UPDATE restaurant_slot_capacity
       SET booked_orders = booked_orders + 1
     WHERE restaurant_id = :r AND slot_start = :s
       AND booked_orders < max_orders AND NOT is_closed
    RETURNING id

Two customers racing for the last place: the second UPDATE waits for the
first one's row lock, re-reads the row, finds it full, and changes nothing.
And CHECK (booked_orders <= max_orders) stops any code path that forgets the
WHERE clause.

Releasing is guarded by orders.capacity_released_at, set in the same
transaction with "WHERE capacity_released_at IS NULL": a second release of the
same order (a retry, two cancel taps, the timeout job and a cancel at once)
finds it already set and gives nothing back twice.
"""

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.modules.delivery.model import DispatchConfig, RestaurantSlotCapacity
from app.modules.orders.model import Order
from app.modules.restaurants.model import Restaurant


def default_capacity(restaurant: Restaurant, cfg: DispatchConfig) -> int:
    """The restaurant's own limit if an admin set one, else the platform default.
    (Version 1 is a fixed number per slot. A smarter version would derive it
    from the kitchen's current load and dish prep times; this is the one place
    to change.)"""
    if restaurant.kitchen_capacity_per_slot is not None:
        return restaurant.kitchen_capacity_per_slot
    return cfg.default_kitchen_capacity


def has_room(
    db: Session, restaurant: Restaurant, slot_starts: list[datetime], cfg: DispatchConfig
) -> dict[datetime, bool]:
    """For showing slots (not authoritative): does the kitchen have room in each?"""
    rows = {
        r.slot_start: r
        for r in db.execute(
            select(RestaurantSlotCapacity).where(
                RestaurantSlotCapacity.restaurant_id == restaurant.id,
                RestaurantSlotCapacity.slot_start.in_(slot_starts),
            )
        ).scalars()
    }
    default = default_capacity(restaurant, cfg)
    out = {}
    for start in slot_starts:
        row = rows.get(start)
        out[start] = default > 0 if row is None else (not row.is_closed and row.booked_orders < row.max_orders)
    return out


def ensure_row(db: Session, restaurant: Restaurant, slot_start: datetime, cfg: DispatchConfig) -> None:
    """Create the slot's counter from the restaurant's default, if it doesn't exist yet.
    ON CONFLICT DO NOTHING: two first bookings at once can't create two rows."""
    db.execute(
        insert(RestaurantSlotCapacity)
        .values(
            id=uuid.uuid4(),
            restaurant_id=restaurant.id,
            slot_start=slot_start,
            max_orders=default_capacity(restaurant, cfg),
        )
        .on_conflict_do_nothing(constraint="uq_restaurant_slot_capacity_restaurant_slot")
    )


def reserve(db: Session, restaurant: Restaurant, slot_start: datetime, cfg: DispatchConfig) -> bool:
    """Take one place in this kitchen slot. False if it's full or closed."""
    ensure_row(db, restaurant, slot_start, cfg)
    got = db.execute(
        update(RestaurantSlotCapacity)
        .where(
            RestaurantSlotCapacity.restaurant_id == restaurant.id,
            RestaurantSlotCapacity.slot_start == slot_start,
            RestaurantSlotCapacity.booked_orders < RestaurantSlotCapacity.max_orders,
            RestaurantSlotCapacity.is_closed.is_(False),
        )
        .values(booked_orders=RestaurantSlotCapacity.booked_orders + 1)
        .returning(RestaurantSlotCapacity.id)
    ).scalar_one_or_none()
    return got is not None


def release(db: Session, order: Order) -> bool:
    """Give the order's place back. True if this call released it; False if it
    was already released (or the order never booked a slot)."""
    released_at = db.execute(
        update(Order)
        .where(Order.id == order.id, Order.slot_start.is_not(None), Order.capacity_released_at.is_(None))
        .values(capacity_released_at=func.now())
        .returning(Order.capacity_released_at)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if released_at is None:
        return False
    # Keep the loaded object in step without marking it changed.
    set_committed_value(order, "capacity_released_at", released_at)
    db.execute(
        update(RestaurantSlotCapacity)
        .where(
            RestaurantSlotCapacity.restaurant_id == order.restaurant_id,
            RestaurantSlotCapacity.slot_start == order.slot_start,
            RestaurantSlotCapacity.booked_orders > 0,
        )
        .values(booked_orders=RestaurantSlotCapacity.booked_orders - 1)
    )
    return True
