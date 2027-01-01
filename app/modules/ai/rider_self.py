"""What the Rider help assistant knows about the rider asking: their pay, their
trip, their account, and why offers might not be coming.

Every function takes the rider from the session, never from the model, so a
rider can only ever see their own numbers. The sums are SQL over the same rows
the rider app's home screen reads ("Today: 6 deliveries, ₹318"), with the same
day boundaries, so the assistant and the app always agree.
"""

from datetime import timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.session import transaction
from app.modules.delivery import nearby, presence, riders
from app.modules.delivery.config import get_config
from app.modules.delivery.model import AssignmentStatus, RiderAccountStatus, RiderAssignment
from app.modules.menu.repository import db_now
from app.modules.orders.dispatch import ACTIVE, business_day, today
from app.modules.orders.model import Order, OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import User

Period = Literal["today", "week", "month"]
DAYS: dict[str, int] = {"today": 1, "week": 7, "month": 30}


def _local(at, settings: Settings) -> str:
    return at.astimezone(ZoneInfo(settings.pricing_timezone)).strftime("%I:%M %p").lstrip("0")


def _rupees(value) -> str:
    return str(Decimal(value or 0).quantize(Decimal("1")))


def earnings(db: Session, rider: User, period: Period, settings: Settings | None = None) -> dict:
    """Deliveries and pay over today, the last 7 days or the last 30, counted like
    the app's home screen: delivered orders, by the day they were placed."""
    settings = settings or get_settings()
    day = today(db_now(db), settings)
    start, _ = business_day(day - timedelta(days=DAYS[period] - 1), settings)
    _, end = business_day(day, settings)
    mine = (
        Order.rider_id == rider.id,
        Order.status == OrderStatus.DELIVERED,
        Order.created_at >= start,
        Order.created_at < end,
    )
    n, paid, km = db.execute(
        select(func.count(), func.sum(Order.rider_pay), func.sum(Order.distance_km)).where(*mine)
    ).one()
    out = {
        "period": period,
        "deliveries": n,
        "earned_rupees": _rupees(paid),
        "average_per_delivery_rupees": _rupees(Decimal(paid) / n) if n else None,
        "distance_km": str(Decimal(km or 0).quantize(Decimal("0.1"))),
        "pay_rule": {
            "base_per_delivery_rupees": _rupees(settings.rider_base_pay),
            "per_km_rupees": str(settings.rider_pay_per_km),
        },
        "note": "Pay is the base amount plus a rate per km, set when you accept a trip. Tips and incentives aren't tracked.",
    }
    if period != "today":
        local_day = func.date(func.timezone(settings.pricing_timezone, Order.created_at))
        rows = db.execute(
            select(local_day, func.count(), func.sum(Order.rider_pay))
            .where(*mine)
            .group_by(local_day)
            .order_by(local_day.desc())
        ).all()
        out["by_day"] = [
            {"day": d.strftime("%a %d %b"), "deliveries": c, "earned_rupees": _rupees(p)} for d, c, p in rows
        ]
    return out


def deliveries(db: Session, rider: User, limit: int, settings: Settings | None = None) -> dict:
    """Recent finished deliveries: where from, when, the distance and the pay. No
    customer addresses: a finished trip doesn't need them."""
    settings = settings or get_settings()
    rows = db.execute(
        select(Order, Restaurant.name)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.rider_id == rider.id, Order.status.in_((OrderStatus.DELIVERED, OrderStatus.CANCELLED)))
        .order_by(Order.created_at.desc())
        .limit(limit)
    ).all()
    tz = ZoneInfo(settings.pricing_timezone)
    return {
        "deliveries": [
            {
                "restaurant": name,
                "when": o.created_at.astimezone(tz).strftime("%a %d %b, %I:%M %p"),
                "status": o.status.value,
                "distance_km": str(o.distance_km) if o.distance_km is not None else None,
                "pay_rupees": _rupees(o.rider_pay) if o.status is OrderStatus.DELIVERED else "0",
            }
            for o, name in rows
        ]
    }


def _next_step(stops, offer, settings: Settings) -> str:
    """One sentence, written here from the trip's real state (never by the model)."""
    if not stops:
        if offer:
            return (
                f"You have an offer from {offer.restaurant_name}: {offer.order_count} order(s) for "
                f"₹{_rupees(offer.rider_pay)}. Accept or decline it in the app before {_local(offer.expires_at, settings)}."
            )
        return "You have no trip in hand."
    cooking = [s for s in stops if s.status in (OrderStatus.ACCEPTED, OrderStatus.PREPARING)]
    to_collect = [s for s in stops if s.status is OrderStatus.READY]
    carrying = sorted((s for s in stops if s.status is OrderStatus.OUT_FOR_DELIVERY), key=lambda s: s.sequence)
    if to_collect:
        s = to_collect[0]
        more = f" ({len(to_collect)} orders)" if len(to_collect) > 1 else ""
        return f"Pick up at {s.restaurant_name}, {s.restaurant_address}{more}. The food is packed."
    if cooking:
        s = cooking[0]
        return f"Go to {s.restaurant_name}, {s.restaurant_address}. The kitchen is still preparing the food."
    s = carrying[0]
    by = f" by {_local(s.deliver_by, settings)}" if s.deliver_by else ""
    return f"Deliver stop {s.sequence} to {s.delivery_address}{by}."


def trip(db: Session, rider: User, settings: Settings | None = None) -> dict:
    """The trip in hand (stops in order) and any offer waiting for an answer."""
    settings = settings or get_settings()
    day = riders.my_day(db, rider, settings)
    return {
        "next_step": _next_step(day.active, day.offer, settings),
        "stops": [
            {
                "stop": s.sequence,
                "status": s.status.value,
                "restaurant": s.restaurant_name,
                "restaurant_address": s.restaurant_address,
                "deliver_to": s.delivery_address if s.status is OrderStatus.OUT_FOR_DELIVERY else None,
                "items": s.item_count,
                "pay_rupees": _rupees(s.rider_pay),
                "deliver_by": _local(s.deliver_by, settings) if s.deliver_by else None,
            }
            for s in day.active
        ],
        "offer": None
        if day.offer is None
        else {
            "restaurant": day.offer.restaurant_name,
            "orders": day.offer.order_count,
            "pay_rupees": _rupees(day.offer.rider_pay),
            "distance_km": str(day.offer.total_distance_km),
            "answer_by": _local(day.offer.expires_at, settings),
        },
    }


def status(db: Session, rider: User) -> dict:
    """The account as the rider app shows it, plus how fresh the app's location is."""
    with transaction(db):  # the first look creates the profile, as the app does
        profile = riders.profile_for(db, rider)
    seen = profile.last_seen_at
    return {
        "online": profile.is_online,
        "account_status": profile.account_status.value,
        "rating": str(profile.rating) if profile.rating is not None else None,
        "rating_count": profile.rating_count,
        "vehicle": profile.vehicle.value,
        "bag_size": profile.max_orders,
        "location_set": profile.latitude is not None,
        "app_last_reported_minutes_ago": None if seen is None else int((db_now(db) - seen).total_seconds() // 60),
    }


def why_no_offers(db: Session, rider: User, settings: Settings | None = None) -> dict:
    """The same conditions the dispatcher checks before offering a rider a trip
    (dispatcher.free_riders), in order, each with what to do about it; then
    whether any packed food is waiting within the pickup radius."""
    settings = settings or get_settings()
    with transaction(db):
        profile = riders.profile_for(db, rider)
    cfg = get_config(db)
    now = db_now(db)
    stale = timedelta(minutes=cfg.rider_stale_minutes)
    reporting = (
        profile.last_seen_at is not None and now - profile.last_seen_at <= stale and not presence.silent([rider.id])
    )
    has_trip = db.scalar(select(func.count()).where(Order.rider_id == rider.id, Order.status.in_(ACTIVE))) > 0
    offer_waiting = (
        db.scalar(
            select(func.count()).where(
                RiderAssignment.rider_id == rider.id, RiderAssignment.status == AssignmentStatus.OFFERED
            )
        )
        > 0
    )
    active = profile.account_status is RiderAccountStatus.ACTIVE
    status_word = profile.account_status.value.replace("_", " ").lower()
    checks = [
        (
            "Account is active",
            active,
            "Active."
            if active
            else f"Your account is {status_word}. An admin decides that; offers start once it's active.",
        ),
        (
            "You're online",
            profile.is_online,
            "Online." if profile.is_online else "You're offline. Go online in the app.",
        ),
        (
            "The app is reporting your location",
            reporting,
            "Reporting."
            if reporting
            else "We haven't heard from the app recently. Keep it open on your screen with location on.",
        ),
        (
            "No trip or offer in hand",
            not has_trip and not offer_waiting,
            "Free."
            if not has_trip and not offer_waiting
            else "You have an offer waiting: answer it in the app."
            if offer_waiting
            else "New offers come after you finish the trip you're on.",
        ),
    ]
    board = nearby.board(db, rider, settings)
    waiting_here = sum(len(r.batches) + (1 if r.waiting else 0) for r in board.restaurants)
    checks.append(
        (
            "Packed food waiting near you",
            waiting_here > 0,
            f"{waiting_here} pickup(s) within {board.radius_km} km."
            if waiting_here
            else (
                f"Nothing packed within {board.radius_km} km right now"
                + (
                    f"; {board.outside_range} order(s) waiting further away, the nearest {board.nearest_outside_km} km."
                    if board.outside_range
                    else "."
                )
            ),
        )
    )
    problem = next((c for c in checks if not c[1]), None)
    return {
        "checks": [{"check": name, "ok": ok, "detail": detail} for name, ok, detail in checks],
        "first_problem": problem[0] if problem else None,
        "pickup_radius_km": str(board.radius_km),
    }
