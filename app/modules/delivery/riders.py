"""The rider app's backend: going online, location heartbeats, and "my day"."""

from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings, get_settings
from app.core.exceptions import Conflict
from app.database.session import transaction
from app.modules.delivery import presence, tracking
from app.modules.delivery.availability import invalidate
from app.modules.delivery.config import get_config
from app.modules.delivery.dispatcher import kick
from app.modules.delivery.model import (
    AssignmentStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    LocationSource,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.schema import RiderDay, RiderOffer, RiderStatusIn, RiderStop
from app.modules.menu import repository as menu_repo
from app.modules.orders.dispatch import ACTIVE, business_day, rider_order, rider_pay_for, today
from app.modules.orders.model import Order, OrderItem, OrderStatus
from app.modules.orders.schema import GeoPoint
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import User


def profile_for(db: Session, rider: User, lock: bool = False) -> RiderProfile:
    """Every rider gets a profile the first time they open the app (offline, a bike, 2 orders,
    PENDING_VERIFICATION). Looks first and inserts only when missing: an INSERT ... ON
    CONFLICT DO NOTHING on every call would draw a number from rider_code_seq each
    time (a sequence never gives a number back), leaving big gaps in the rider IDs."""
    stmt = select(RiderProfile).where(RiderProfile.user_id == rider.id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    profile = db.execute(stmt).scalar_one_or_none()
    if profile is None:
        db.execute(insert(RiderProfile).values(user_id=rider.id).on_conflict_do_nothing())
        profile = db.execute(stmt).scalar_one()
    return profile


# Why a rider can't go online, in the rider's words.
NOT_ALLOWED_TO_WORK = {
    RiderAccountStatus.PENDING_VERIFICATION: "Your rider account is waiting for verification by QuickServe",
    RiderAccountStatus.SUSPENDED: "Your rider account is suspended. Please contact QuickServe support",
    RiderAccountStatus.DEACTIVATED: "Your rider account is deactivated. Please contact QuickServe support",
}


def set_status(db: Session, rider: User, body: RiderStatusIn) -> RiderProfile:
    with transaction(db):
        profile = profile_for(db, rider, lock=True)
        now = menu_repo.db_now(db)
        if body.online and profile.account_status is not RiderAccountStatus.ACTIVE:
            raise Conflict(NOT_ALLOWED_TO_WORK[profile.account_status])
        if body.online and body.location is None and profile.latitude is None:
            # Offers and the nearby board are worked out from where the rider is.
            raise Conflict("Choose where you are before going online")
        if not body.online:
            accepted = db.execute(
                select(RiderAssignment.id).where(
                    RiderAssignment.rider_id == rider.id, RiderAssignment.status == AssignmentStatus.ACCEPTED
                )
            ).first()
            if accepted:
                raise Conflict("Finish (or give back) your current delivery before going offline")
            # An open offer can't wait for someone who's left: it lapses now
            # (EXPIRED, not REJECTED: they may get it again when they're back).
            db.execute(
                update(RiderAssignment)
                .where(RiderAssignment.rider_id == rider.id, RiderAssignment.status == AssignmentStatus.OFFERED)
                .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason="Went offline")
            )
        profile.is_online = body.online
        profile.last_seen_at = now
        if body.location is not None:
            profile.latitude = Decimal(str(body.location.lat))
            profile.longitude = Decimal(str(body.location.lng))
        invalidate(db)  # riders changed: slot answers may change
    if body.online:
        presence.beat(rider.id)  # before the pass below, or it would skip them as silent
        kick(db)  # a batch may have been waiting for exactly this rider
    else:
        presence.clear(rider.id)
    return profile


def heartbeat(db: Session, rider: User, location: GeoPoint) -> RiderProfile:
    """The app reports every ~30 s while online (15 s on a trip). Doesn't clear the
    slot cache (that would happen every few seconds); the cache's TTL covers small
    moves. The point is also kept for live tracking, but only while the rider is
    online or delivering, and at most one every few seconds (tracking.record)."""
    source = LocationSource(getattr(location, "source", "MANUAL"))
    with transaction(db):
        profile = profile_for(db, rider, lock=True)
        now = menu_repo.db_now(db)
        profile.latitude = Decimal(str(location.lat))
        profile.longitude = Decimal(str(location.lng))
        profile.last_seen_at = now
        tracking.record(db, profile, location, source, getattr(location, "accuracy_m", None), now)
    presence.beat(rider.id)
    return profile


def _offer(db: Session, rider: User, settings: Settings) -> RiderOffer | None:
    now = menu_repo.db_now(db)
    a = db.execute(
        select(RiderAssignment).where(
            RiderAssignment.rider_id == rider.id,
            RiderAssignment.status == AssignmentStatus.OFFERED,
            RiderAssignment.expires_at >= now,
        )
    ).scalar_one_or_none()
    if a is None:
        return None
    batch = db.get(DeliveryBatch, a.batch_id)
    restaurant = db.get(Restaurant, batch.restaurant_id)
    orders = (
        db.execute(
            select(Order)
            .join(DeliveryBatchOrder, DeliveryBatchOrder.order_id == Order.id)
            .where(DeliveryBatchOrder.batch_id == batch.id, DeliveryBatchOrder.released_at.is_(None))
        )
        .scalars()
        .all()
    )
    items = db.execute(
        select(func.coalesce(func.sum(OrderItem.quantity), 0)).where(OrderItem.order_id.in_([o.id for o in orders]))
    ).scalar_one()
    return RiderOffer(
        assignment_id=a.id,
        expires_at=a.expires_at,
        restaurant_name=restaurant.name,
        restaurant_address=restaurant.address,
        order_count=len(orders),
        item_count=items,
        total_distance_km=sum((o.distance_km or Decimal("0") for o in orders), Decimal("0")),
        rider_pay=sum((rider_pay_for(o.distance_km, settings) for o in orders), Decimal("0")),
        deliver_by=batch.deliver_by,
    )


def _active(db: Session, rider: User) -> list[RiderStop]:
    rows = db.execute(
        select(Order, DeliveryBatchOrder.sequence)
        .outerjoin(
            DeliveryBatchOrder,
            (DeliveryBatchOrder.order_id == Order.id) & DeliveryBatchOrder.released_at.is_(None),
        )
        .where(Order.rider_id == rider.id, Order.status.in_(ACTIVE))
        .order_by(DeliveryBatchOrder.sequence.nulls_last(), Order.created_at)
    ).all()
    return [
        RiderStop(**rider_order(db, o).model_dump(), sequence=seq or i, deliver_by=o.slot_end)
        for i, (o, seq) in enumerate(rows, start=1)
    ]


def my_day(db: Session, rider: User, settings: Settings | None = None) -> RiderDay:
    """The rider app's home: online?, an offer to answer, the batch in hand, today's earnings."""
    settings = settings or get_settings()
    with transaction(db):
        profile = profile_for(db, rider)
        now = menu_repo.db_now(db)
        start, end = business_day(today(now, settings), settings)
        delivered = (
            db.execute(
                select(Order)
                .where(
                    Order.rider_id == rider.id,
                    Order.status == OrderStatus.DELIVERED,
                    Order.created_at >= start,
                    Order.created_at < end,
                )
                .order_by(Order.created_at.desc())
                .options(selectinload(Order.items))
            )
            .scalars()
            .all()
        )
        # Load what rider_order() reads up front: one query for the restaurants and
        # one for the items, instead of two per delivery (an N+1 the tracer flagged
        # on the live site: 35 queries for a rider with 26 deliveries).
        restaurants = {
            r.id: r
            for r in db.execute(select(Restaurant).where(Restaurant.id.in_({o.restaurant_id for o in delivered})))
            .scalars()
            .all()
        }
        cfg = get_config(db)
        return RiderDay(
            online=profile.is_online,
            account_status=profile.account_status,
            rating=profile.rating,
            rating_count=profile.rating_count,
            vehicle=profile.vehicle,
            max_orders=profile.max_orders,
            location=None
            if profile.latitude is None
            else GeoPoint(lat=float(profile.latitude), lng=float(profile.longitude)),
            pickup_radius_km=cfg.rider_pickup_radius_km,
            offer=_offer(db, rider, settings),
            active=_active(db, rider),
            delivered_today=[rider_order(db, o, restaurants[o.restaurant_id]) for o in delivered],
            deliveries_today=len(delivered),
            earnings_today=sum((o.rider_pay or Decimal("0") for o in delivered), Decimal("0")),
        )
