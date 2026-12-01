"""Live rider tracking and investigation alerts (Rider Management, phase 3).

What is recorded, and when (privacy first):
  - A location is stored only while the rider is ONLINE (they started a shift
    by going online) or CARRYING a delivery. Offline riders send nothing, and
    the server would store nothing if they did.
  - At most one point every LOCATION_MIN_INTERVAL seconds per rider, however
    often the app reports. The app reports every 30 s while waiting and every
    15 s on a trip: enough to draw a route, light on battery and data.
  - Points older than settings.location_retention_days (30) are deleted by the
    worker. Alerts keep the one point where they were noticed, as evidence.
  - The rider app shows that location is being shared and when it last was.

Alerts are signals for a person to look into, never proof and never acted on
automatically. Each threshold is deliberately generous and accounts for GPS
accuracy, because a phone in a pocket between tall buildings can be 100 m out,
traffic stops everyone, and a customer may take ten minutes to come down:

  GPS_LOST         no location at all for GPS_GAP while carrying a delivery
  LONG_STOP        GPS points staying within max(75 m, 2 x accuracy) for
                   LONG_STOP, away from the restaurant and every door
  ROUTE_DEVIATION  two GPS points in a row, a minute or more apart, more than
                   max(1.5 km, 3 x accuracy) from the planned route (straight
                   lines between stops: QuickServe has no road map, so the
                   margin is wide)
  DELAYED          DELAYED_GRACE past the trip's promised time, not delivered
  COMPLETED_FAR    marked delivered with the last GPS point (within 3 minutes)
                   more than 500 m + accuracy from the customer's address

Only GPS points count for movement alerts: a MANUAL location is an area the
rider picked, not where they are, so it can't show a stop or a detour.
"""

import logging
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.config import Settings, get_settings
from app.core.exceptions import Conflict, NotFound
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery.config import get_config
from app.modules.delivery.config import travel as make_travel
from app.modules.delivery.fleet_ids import FLEET_DOMAIN
from app.modules.delivery.model import (
    AlertKind,
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    LocationSource,
    ReportStatus,
    RiderAlert,
    RiderAlertEvent,
    RiderAssignment,
    RiderLocationPing,
    RiderProfile,
)
from app.modules.delivery.tracking_schema import (
    AlertEventOut,
    AlertOut,
    AlertPage,
    MyLocations,
    StopOut,
    TrackDetail,
    TrackedRider,
    TrackPoint,
    TripOut,
)
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderStatus
from app.modules.orders.schema import GeoPoint
from app.modules.pricing.geo import straight_line_km
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.tracking")

LOCATION_MIN_INTERVAL = timedelta(seconds=10)
GPS_GAP = timedelta(minutes=5)
LONG_STOP = timedelta(minutes=10)
STOP_RADIUS_M = 75
NEAR_A_STOP_M = 150  # waiting at the restaurant or a door is the job, not a "stop"
DEVIATION_KM = 1.5
DELAYED_GRACE = timedelta(minutes=10)
FAR_FROM_DOOR_M = 500
FRESH = timedelta(seconds=30)  # a kept point this close to the last heartbeat is that heartbeat
OPEN = (ReportStatus.OPEN, ReportStatus.INVESTIGATING)
NEXT: dict[ReportStatus, tuple[ReportStatus, ...]] = {
    ReportStatus.OPEN: (ReportStatus.INVESTIGATING, ReportStatus.RESOLVED, ReportStatus.DISMISSED),
    ReportStatus.INVESTIGATING: (ReportStatus.INVESTIGATING, ReportStatus.RESOLVED, ReportStatus.DISMISSED),
    ReportStatus.RESOLVED: (ReportStatus.INVESTIGATING,),
    ReportStatus.DISMISSED: (ReportStatus.INVESTIGATING,),
}

Point = tuple[float, float]


# ---------- geometry (small distances: a flat local projection is accurate enough) ----------


def km(a: Point, b: Point) -> float:
    return straight_line_km(a[0], a[1], b[0], b[1])


def km_to_segment(p: Point, a: Point, b: Point) -> float:
    """Distance from p to the segment a-b, projecting onto a flat plane around p
    (error well under 1% at city scale)."""
    k = 111.32  # km per degree of latitude
    cos = math.cos(math.radians(p[0]))

    def xy(q: Point) -> tuple[float, float]:
        return ((q[1] - p[1]) * k * cos, (q[0] - p[0]) * k)

    (ax, ay), (bx, by) = xy(a), xy(b)
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    return math.hypot(ax + t * dx, ay + t * dy)


def km_to_route(p: Point, route: list[Point]) -> float:
    if len(route) == 1:
        return km(p, route[0])
    return min(km_to_segment(p, a, b) for a, b in zip(route, route[1:], strict=False))


def _pt(lat, lng) -> Point:
    return (float(lat), float(lng))


# ---------- recording ----------


def carrying(db: Session, rider_id: uuid.UUID) -> bool:
    return db.execute(
        select(
            exists().where(RiderAssignment.rider_id == rider_id, RiderAssignment.status == AssignmentStatus.ACCEPTED)
        )
    ).scalar_one()


def record(
    db: Session,
    profile: RiderProfile,
    at: GeoPoint,
    source: LocationSource,
    accuracy_m: int | None,
    now: datetime,
) -> bool:
    """Store a point if the rider is online or on a delivery, and the last one is
    old enough. Inside the caller's transaction. True if stored."""
    on_delivery = carrying(db, profile.user_id)
    if not (profile.is_online or on_delivery):
        return False  # no shift, no trip: nothing is recorded
    last = db.execute(
        select(func.max(RiderLocationPing.recorded_at)).where(RiderLocationPing.rider_id == profile.user_id)
    ).scalar_one_or_none()
    if last is not None and now - last < LOCATION_MIN_INTERVAL:
        return False
    db.add(
        RiderLocationPing(
            rider_id=profile.user_id,
            recorded_at=now,
            latitude=Decimal(str(round(at.lat, 6))),
            longitude=Decimal(str(round(at.lng, 6))),
            accuracy_m=accuracy_m,
            source=source,
            on_delivery=on_delivery,
        )
    )
    return True


def purge_old_locations(db: Session, settings: Settings | None = None, batch: int = 5000) -> int:
    """Delete points past the retention period, a batch at a time (short locks)."""
    settings = settings or get_settings()
    with transaction(db):
        cutoff = db_now(db) - timedelta(days=settings.location_retention_days)
        ids = select(RiderLocationPing.id).where(RiderLocationPing.recorded_at < cutoff).limit(batch)
        deleted = db.execute(delete(RiderLocationPing).where(RiderLocationPing.id.in_(ids))).rowcount
    if deleted:
        log_event(log, logging.INFO, "old rider locations deleted", rows=deleted)
    return deleted


def my_locations(db: Session, rider: User, hours: int, settings: Settings | None = None) -> MyLocations:
    """A rider's own recent points: they can see exactly what was recorded."""
    settings = settings or get_settings()
    with transaction(db):
        since = db_now(db) - timedelta(hours=hours)
        profile = db.get(RiderProfile, rider.id)
        rows = db.execute(
            select(RiderLocationPing)
            .where(RiderLocationPing.rider_id == rider.id, RiderLocationPing.recorded_at >= since)
            .order_by(RiderLocationPing.recorded_at)
        ).scalars()
        return MyLocations(
            sharing=bool(profile and profile.is_online) or carrying(db, rider.id),
            retention_days=settings.location_retention_days,
            points=[_track_point(p) for p in rows],
        )


def _track_point(p: RiderLocationPing) -> TrackPoint:
    return TrackPoint(
        lat=float(p.latitude), lng=float(p.longitude), at=p.recorded_at, source=p.source, accuracy_m=p.accuracy_m
    )


# ---------- the live picture ----------


@dataclass
class Trip:
    batch: DeliveryBatch
    restaurant: Restaurant
    stops: list[tuple[DeliveryBatchOrder, Order]]  # in delivery order
    accepted_at: datetime

    @property
    def picked_up(self) -> bool:
        return any(o.status in (OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED) for _, o in self.stops)

    @property
    def remaining(self) -> list[Order]:
        return [o for _, o in self.stops if o.status is not OrderStatus.DELIVERED]

    def planned_route(self) -> list[Point]:
        route = [_pt(self.restaurant.latitude, self.restaurant.longitude)]
        route += [_pt(o.delivery_latitude, o.delivery_longitude) for _, o in self.stops]
        return route


def _trips(db: Session, rider_ids: list[uuid.UUID] | None = None) -> dict[uuid.UUID, Trip]:
    """Every rider's accepted trip, with its stops: a few queries for all of them."""
    q = (
        select(RiderAssignment.rider_id, RiderAssignment.accepted_at, DeliveryBatch, Restaurant)
        .join(DeliveryBatch, DeliveryBatch.id == RiderAssignment.batch_id)
        .join(Restaurant, Restaurant.id == DeliveryBatch.restaurant_id)
        .where(RiderAssignment.status == AssignmentStatus.ACCEPTED, DeliveryBatch.status == BatchStatus.ASSIGNED)
    )
    if rider_ids is not None:
        q = q.where(RiderAssignment.rider_id.in_(rider_ids))
    rows = db.execute(q).all()
    if not rows:
        return {}
    stops = db.execute(
        select(DeliveryBatchOrder, Order)
        .join(Order, Order.id == DeliveryBatchOrder.order_id)
        .where(DeliveryBatchOrder.batch_id.in_([b.id for _, _, b, _ in rows]), DeliveryBatchOrder.released_at.is_(None))
        .order_by(DeliveryBatchOrder.sequence)
        .execution_options(populate_existing=True)
    ).all()
    by_batch: dict[uuid.UUID, list] = {}
    for m, o in stops:
        by_batch.setdefault(m.batch_id, []).append((m, o))
    return {
        rid: Trip(batch=b, restaurant=r, stops=by_batch.get(b.id, []), accepted_at=at or b.created_at)
        for rid, at, b, r in rows
    }


def _eta(trip: Trip, here: Point | None, now: datetime, cfg, settings) -> datetime | None:
    """When the last remaining door is reached, from where the rider is now.
    Same estimate as the dispatcher (straight line x detour at the rider speed,
    plus a handover at each stop): no live traffic, so it's approximate."""
    if here is None or not trip.remaining:
        return None
    travel = make_travel(cfg, settings)
    route = [] if trip.picked_up else [_pt(trip.restaurant.latitude, trip.restaurant.longitude)]
    route += [_pt(o.delivery_latitude, o.delivery_longitude) for o in trip.remaining]
    minutes, at = 0.0, here
    for stop in route:
        minutes += travel(at, stop) + float(cfg.handover_minutes)
        at = stop
    return now + timedelta(minutes=minutes)


def _latest_points(db: Session, rider_ids: list[uuid.UUID]) -> dict[uuid.UUID, RiderLocationPing]:
    if not rider_ids:
        return {}
    newest = (
        select(RiderLocationPing.rider_id, func.max(RiderLocationPing.recorded_at).label("at"))
        .where(RiderLocationPing.rider_id.in_(rider_ids))
        .group_by(RiderLocationPing.rider_id)
        .subquery()
    )
    rows = db.execute(
        select(RiderLocationPing).join(
            newest, (newest.c.rider_id == RiderLocationPing.rider_id) & (newest.c.at == RiderLocationPing.recorded_at)
        )
    ).scalars()
    return {p.rider_id: p for p in rows}


def _tracked(profile, user, trip: Trip | None, point, open_alerts: int, now, cfg, settings) -> TrackedRider:
    # The profile holds the last location the app reported (or the fleet's home
    # spot). The newest kept point adds its source and accuracy when it is that
    # same report; an older point (a finished simulated trip) is not "now".
    if point is not None and (profile.last_seen_at is None or point.recorded_at >= profile.last_seen_at - FRESH):
        here = _pt(point.latitude, point.longitude)
        updated, source, accuracy = point.recorded_at, point.source, point.accuracy_m
    elif profile.latitude is not None:
        here = _pt(profile.latitude, profile.longitude)
        updated, source, accuracy = profile.last_seen_at, None, None
    else:
        here, updated, source, accuracy = None, profile.last_seen_at, None, None
    age = (now - updated).total_seconds() if updated else None
    trip_out = None
    if trip is not None:
        eta = _eta(trip, here, now, cfg, settings)
        trip_out = TripOut(
            batch_id=trip.batch.id,
            restaurant=trip.restaurant.name,
            pickup=GeoPoint(lat=float(trip.restaurant.latitude), lng=float(trip.restaurant.longitude)),
            picked_up=trip.picked_up,
            deliver_by=trip.batch.deliver_by,
            eta_at=eta,
            running_late=bool(eta and eta > trip.batch.deliver_by) or now > trip.batch.deliver_by,
            stops=[
                StopOut(
                    order_id=o.id,
                    sequence=m.sequence,
                    drop=GeoPoint(lat=float(o.delivery_latitude), lng=float(o.delivery_longitude)),
                    status=o.status,
                    planned_at=m.eta_at,
                )
                for m, o in trip.stops
            ],
        )
    return TrackedRider(
        user_id=user.id,
        name=user.name,
        rider_code=profile.rider_code,
        is_demo_fleet=user.email.endswith("@" + FLEET_DOMAIN),
        is_online=profile.is_online,
        location=GeoPoint(lat=here[0], lng=here[1]) if here else None,
        location_source=source,
        accuracy_m=accuracy,
        last_update=updated,
        seconds_since_update=int(age) if age is not None else None,
        tracking_lost=trip is not None and (age is None or age > GPS_GAP.total_seconds()),
        trip=trip_out,
        open_alerts=open_alerts,
    )


def _open_alert_counts(db: Session, rider_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not rider_ids:
        return {}
    return dict(
        db.execute(
            select(RiderAlert.rider_id, func.count())
            .where(RiderAlert.rider_id.in_(rider_ids), RiderAlert.status.in_(OPEN))
            .group_by(RiderAlert.rider_id)
        ).all()
    )


def active_riders(db: Session, settings: Settings | None = None) -> list[TrackedRider]:
    """Riders on a shift (online, recently seen) or carrying a delivery."""
    settings = settings or get_settings()
    with transaction(db):
        now = db_now(db)
        cfg = get_config(db)
        trips = _trips(db)
        rows = db.execute(
            select(RiderProfile, User)
            .join(User, User.id == RiderProfile.user_id)
            .where(
                User.role == Role.RIDER,
                (
                    RiderProfile.is_online
                    & (RiderProfile.last_seen_at >= now - timedelta(minutes=cfg.rider_stale_minutes))
                )
                | RiderProfile.user_id.in_(list(trips)),
            )
            .order_by(User.name)
        ).all()
        ids = [p.user_id for p, _ in rows]
        points = _latest_points(db, ids)
        alerts = _open_alert_counts(db, ids)
        return [
            _tracked(p, u, trips.get(p.user_id), points.get(p.user_id), alerts.get(p.user_id, 0), now, cfg, settings)
            for p, u in rows
        ]


def rider_track(db: Session, rider_id: uuid.UUID, settings: Settings | None = None) -> TrackDetail:
    """One rider: the live picture, the planned route, the route actually taken
    on this trip (or the last hour), and this rider's alerts."""
    settings = settings or get_settings()
    with transaction(db):
        now = db_now(db)
        cfg = get_config(db)
        row = db.execute(
            select(RiderProfile, User)
            .join(User, User.id == RiderProfile.user_id)
            .where(RiderProfile.user_id == rider_id)
        ).first()
        if row is None:
            raise NotFound("Rider not found")
        profile, user = row
        trip = _trips(db, [rider_id]).get(rider_id)
        since = trip.accepted_at if trip else now - timedelta(hours=1)
        points = list(
            db.execute(
                select(RiderLocationPing)
                .where(RiderLocationPing.rider_id == rider_id, RiderLocationPing.recorded_at >= since)
                .order_by(RiderLocationPing.recorded_at.desc())
                .limit(500)
            ).scalars()
        )[::-1]
        latest = _latest_points(db, [rider_id]).get(rider_id)
        alerts = _alerts(
            db,
            select(RiderAlert)
            .where(RiderAlert.rider_id == rider_id)
            .order_by(RiderAlert.first_seen_at.desc())
            .limit(20),
        )
        tracked = _tracked(profile, user, trip, latest, sum(a.status in OPEN for a in alerts), now, cfg, settings)
        return TrackDetail(
            **tracked.model_dump(),
            planned_route=[GeoPoint(lat=a, lng=b) for a, b in trip.planned_route()] if trip else [],
            actual_route=[_track_point(p) for p in points],
            alerts=alerts,
        )


# ---------- alerts: detection ----------


def _raise(
    db: Session,
    rider_id: uuid.UUID,
    kind: AlertKind,
    summary: str,
    now: datetime,
    batch_id: uuid.UUID | None = None,
    order_id: uuid.UUID | None = None,
    metric: float | None = None,
    where: Point | None = None,
) -> bool:
    """Open an alert, or refresh the one already open for this rider, trip and kind.
    True if a new one was opened."""
    existing = db.execute(
        select(RiderAlert).where(
            RiderAlert.rider_id == rider_id,
            RiderAlert.kind == kind,
            RiderAlert.batch_id.is_(None) if batch_id is None else RiderAlert.batch_id == batch_id,
            RiderAlert.order_id.is_(None) if order_id is None else RiderAlert.order_id == order_id,
            RiderAlert.status.in_(OPEN),
        )
    ).scalar_one_or_none()
    value = Decimal(str(round(metric, 2))) if metric is not None else None
    if existing is not None:
        existing.still_happening, existing.last_seen_at, existing.summary = True, now, summary
        if value is not None:
            existing.metric = value
        return False
    try:
        with db.begin_nested():
            alert = RiderAlert(
                rider_id=rider_id,
                batch_id=batch_id,
                order_id=order_id,
                kind=kind,
                summary=summary,
                metric=value,
                latitude=Decimal(str(round(where[0], 6))) if where else None,
                longitude=Decimal(str(round(where[1], 6))) if where else None,
                first_seen_at=now,
                last_seen_at=now,
            )
            db.add(alert)
            db.flush()
            db.add(
                RiderAlertEvent(
                    alert_id=alert.id,
                    from_status=None,
                    to_status=ReportStatus.OPEN,
                    note=f"Noticed automatically: {summary}",
                    admin_id=None,
                )
            )
    except IntegrityError:
        return False  # another pass opened it a moment ago
    log_event(log, logging.INFO, "rider alert", rider_id=rider_id, kind=kind.value, summary=summary)
    return True


def _settle(db: Session, rider_id: uuid.UUID, batch_id: uuid.UUID, happening: set[AlertKind], now: datetime) -> None:
    """Alerts for this trip that are no longer happening say so (the record stays)."""
    for alert in db.execute(
        select(RiderAlert).where(
            RiderAlert.rider_id == rider_id,
            RiderAlert.batch_id == batch_id,
            RiderAlert.status.in_(OPEN),
            RiderAlert.kind.in_(
                (AlertKind.GPS_LOST, AlertKind.LONG_STOP, AlertKind.ROUTE_DEVIATION, AlertKind.DELAYED)
            ),
        )
    ).scalars():
        alert.still_happening = alert.kind in happening


def _near_any(p: Point, places: list[Point], metres: float) -> bool:
    return any(km(p, q) * 1000 <= metres for q in places)


def detect(db: Session, settings: Settings | None = None) -> int:
    """One pass over every rider on a delivery; returns how many alerts were opened."""
    settings = settings or get_settings()
    opened = 0
    with transaction(db):
        now = db_now(db)
        trips = _trips(db)
        # Alerts from trips that have ended aren't happening any more (they stay open for review).
        db.execute(
            update(RiderAlert)
            .where(
                RiderAlert.status.in_(OPEN),
                RiderAlert.still_happening.is_(True),
                RiderAlert.kind != AlertKind.COMPLETED_FAR,
                RiderAlert.batch_id.not_in([t.batch.id for t in trips.values()] or [uuid.UUID(int=0)]),
            )
            .values(still_happening=False)
        )
        if not trips:
            return 0
        recent = db.execute(
            select(RiderLocationPing)
            .where(
                RiderLocationPing.rider_id.in_(list(trips)),
                RiderLocationPing.recorded_at >= now - (LONG_STOP + timedelta(minutes=5)),
            )
            .order_by(RiderLocationPing.rider_id, RiderLocationPing.recorded_at)
        ).scalars()
        by_rider: dict[uuid.UUID, list[RiderLocationPing]] = {}
        for p in recent:
            by_rider.setdefault(p.rider_id, []).append(p)
        latest = _latest_points(db, list(trips))
        profiles = {
            p.user_id: p
            for p in db.execute(select(RiderProfile).where(RiderProfile.user_id.in_(list(trips)))).scalars()
        }

        for rider_id, trip in trips.items():
            happening: set[AlertKind] = set()
            bid = trip.batch.id
            points = [p for p in by_rider.get(rider_id, []) if p.recorded_at >= trip.accepted_at]
            gps = [p for p in points if p.source is LocationSource.GPS]

            # GPS_LOST: nothing at all from the app for a while (not even a heartbeat).
            last = latest.get(rider_id)
            seen = max(
                filter(None, [last.recorded_at if last else None, profiles[rider_id].last_seen_at]), default=None
            )
            if seen is None or now - seen > GPS_GAP:
                base = max(seen or trip.accepted_at, trip.accepted_at)
                minutes = (now - base).total_seconds() / 60
                if now - base > GPS_GAP:
                    happening.add(AlertKind.GPS_LOST)
                    opened += _raise(
                        db, rider_id, AlertKind.GPS_LOST, f"No location from the app for {minutes:.0f} min during a delivery",
                        now, bid, metric=minutes,
                        where=_pt(last.latitude, last.longitude) if last else None,
                    )  # fmt: skip

            # DELAYED: past the promised time (with grace), something still not delivered.
            if trip.remaining and now > trip.batch.deliver_by + DELAYED_GRACE:
                late = (now - trip.batch.deliver_by).total_seconds() / 60
                happening.add(AlertKind.DELAYED)
                opened += _raise(
                    db, rider_id, AlertKind.DELAYED,
                    f"{late:.0f} min past the promised time, {len(trip.remaining)} still to deliver", now, bid, metric=late,
                )  # fmt: skip

            if len(gps) >= 2:
                stops = [_pt(trip.restaurant.latitude, trip.restaurant.longitude)]
                stops += [_pt(o.delivery_latitude, o.delivery_longitude) for o in trip.remaining]

                # LONG_STOP: GPS points over LONG_STOP all within a small circle, away from the stops.
                window = [p for p in gps if p.recorded_at >= now - LONG_STOP - timedelta(minutes=2)]
                if len(window) >= 4 and window[-1].recorded_at - window[0].recorded_at >= LONG_STOP:
                    centre = (
                        sum(float(p.latitude) for p in window) / len(window),
                        sum(float(p.longitude) for p in window) / len(window),
                    )
                    worst = max((p.accuracy_m or 0) for p in window)
                    radius = max(STOP_RADIUS_M, 2 * worst)
                    still = all(km(centre, _pt(p.latitude, p.longitude)) * 1000 <= radius for p in window)
                    if still and not _near_any(centre, stops, NEAR_A_STOP_M + worst):
                        minutes = (window[-1].recorded_at - window[0].recorded_at).total_seconds() / 60
                        happening.add(AlertKind.LONG_STOP)
                        opened += _raise(
                            db, rider_id, AlertKind.LONG_STOP,
                            f"Stopped for {minutes:.0f} min away from the restaurant and the customers", now, bid,
                            metric=minutes, where=centre,
                        )  # fmt: skip

                # ROUTE_DEVIATION: the last two GPS points, a minute+ apart, both far off the planned route.
                a, b = gps[-2], gps[-1]
                if b.recorded_at - a.recorded_at >= timedelta(minutes=1):
                    route = trip.planned_route()
                    off = [km_to_route(_pt(p.latitude, p.longitude), route) for p in (a, b)]
                    limit = max(DEVIATION_KM, 3 * max(a.accuracy_m or 0, b.accuracy_m or 0) / 1000)
                    if min(off) > limit:
                        happening.add(AlertKind.ROUTE_DEVIATION)
                        opened += _raise(
                            db, rider_id, AlertKind.ROUTE_DEVIATION,
                            f"{off[-1]:.1f} km from the planned route", now, bid, metric=off[-1],
                            where=_pt(b.latitude, b.longitude),
                        )  # fmt: skip
            _settle(db, rider_id, bid, happening, now)
    return opened


def check_completion(db: Session, order: Order) -> None:
    """Inside the DELIVERED transaction: was the rider near the door? Only judged
    from a GPS point in the last 3 minutes; without one, nothing is concluded."""
    if order.rider_id is None or order.delivery_latitude is None:
        return
    now = db_now(db)
    point = db.execute(
        select(RiderLocationPing)
        .where(
            RiderLocationPing.rider_id == order.rider_id,
            RiderLocationPing.source == LocationSource.GPS,
            RiderLocationPing.recorded_at >= now - timedelta(minutes=3),
        )
        .order_by(RiderLocationPing.recorded_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if point is None:
        return
    here = _pt(point.latitude, point.longitude)
    metres = km(here, _pt(order.delivery_latitude, order.delivery_longitude)) * 1000
    if metres > FAR_FROM_DOOR_M + (point.accuracy_m or 0):
        batch_id = db.execute(
            select(DeliveryBatchOrder.batch_id).where(DeliveryBatchOrder.order_id == order.id)
        ).scalar_one_or_none()
        _raise(
            db, order.rider_id, AlertKind.COMPLETED_FAR,
            f"Marked delivered {metres / 1000:.1f} km from the customer's address", now, batch_id, order.id,
            metric=metres / 1000, where=here,
        )  # fmt: skip


# ---------- alerts: for admins ----------


def _alerts(db: Session, stmt) -> list[AlertOut]:
    alerts = list(db.execute(stmt).scalars())
    if not alerts:
        return []
    users = {u.id: u for u in db.execute(select(User).where(User.id.in_({a.rider_id for a in alerts}))).scalars()}
    codes = dict(
        db.execute(
            select(RiderProfile.user_id, RiderProfile.rider_code).where(RiderProfile.user_id.in_(list(users)))
        ).all()
    )
    admins = aliased(User)
    events: dict[uuid.UUID, list[AlertEventOut]] = {a.id: [] for a in alerts}
    for e, name in db.execute(
        select(RiderAlertEvent, admins.name)
        .outerjoin(admins, admins.id == RiderAlertEvent.admin_id)
        .where(RiderAlertEvent.alert_id.in_(list(events)))
        .order_by(RiderAlertEvent.created_at, RiderAlertEvent.id)
    ).all():
        events[e.alert_id].append(
            AlertEventOut(
                from_status=e.from_status,
                to_status=e.to_status,
                note=e.note,
                by=name or "System",
                created_at=e.created_at,
            )
        )
    return [
        AlertOut(
            id=a.id,
            rider_id=a.rider_id,
            rider_name=users[a.rider_id].name,
            rider_code=codes.get(a.rider_id, ""),
            batch_id=a.batch_id,
            order_id=a.order_id,
            kind=a.kind,
            status=a.status,
            summary=a.summary,
            metric=a.metric,
            location=GeoPoint(lat=float(a.latitude), lng=float(a.longitude)) if a.latitude is not None else None,
            still_happening=a.still_happening,
            first_seen_at=a.first_seen_at,
            last_seen_at=a.last_seen_at,
            events=events[a.id],
        )
        for a in alerts
    ]


def alert_page(
    db: Session,
    statuses: list[ReportStatus] | None = None,
    kind: AlertKind | None = None,
    rider_id: uuid.UUID | None = None,
    page: int = 1,
    page_size: int = 20,
) -> AlertPage:
    with transaction(db):
        base = select(RiderAlert).where(RiderAlert.status.in_(statuses or list(OPEN)))
        if kind is not None:
            base = base.where(RiderAlert.kind == kind)
        if rider_id is not None:
            base = base.where(RiderAlert.rider_id == rider_id)
        total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
        items = _alerts(
            db,
            base.order_by(RiderAlert.first_seen_at.desc(), RiderAlert.id)
            .limit(page_size)
            .offset((page - 1) * page_size),
        )
        open_count = db.execute(select(func.count()).where(RiderAlert.status.in_(OPEN))).scalar_one()
    return AlertPage(items=items, total=total, page=page, page_size=page_size, open=open_count)


def update_alert(db: Session, alert_id: uuid.UUID, to: ReportStatus, note: str, admin: User) -> AlertOut:
    with transaction(db):
        alert = db.execute(select(RiderAlert).where(RiderAlert.id == alert_id).with_for_update()).scalar_one_or_none()
        if alert is None:
            raise NotFound("Alert not found")
        if to not in NEXT[alert.status]:
            raise Conflict(
                f"A {alert.status.value.lower()} alert can't be marked {to.value.lower()}"
                + (" (reopen it first)" if alert.status not in OPEN else "")
            )
        db.add(RiderAlertEvent(alert_id=alert.id, from_status=alert.status, to_status=to, note=note, admin_id=admin.id))
        alert.status = to
    log_event(log, logging.INFO, "rider alert updated", alert_id=alert_id, by=admin.id, to=to.value)
    with transaction(db):
        return _alerts(db, select(RiderAlert).where(RiderAlert.id == alert_id))[0]
