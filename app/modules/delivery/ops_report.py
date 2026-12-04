"""What needs an operations admin's attention right now (agentic AI, phase 3).

Deterministic and read-only: it is computed from the live tracking picture
and the order tables, and it changes nothing. The Rider Operations assistant
reads it through a tool; the admin Assistant page shows it directly, so it
works with no LLM at all.

Three kinds of exception. Each threshold is generous, because each is a
signal for a person to look into, never proof that a rider did anything
wrong (see tracking.py for the same reasoning about alerts):

  app_not_reporting  carrying a delivery, and no location from the app for
                     longer than tracking.GPS_GAP (5 min). A flat battery, a
                     tunnel, an app the phone killed, or a real problem: the
                     admin calls the rider to find out.
  running_late       a trip already past its promised time, or one whose
                     estimate says it will be (same estimate as Live tracking:
                     straight lines, no traffic, so approximate).
  waiting_for_rider  a READY order nobody has picked up for longer than
                     WAITING (5 min): food going cold at the restaurant. Says
                     how far dispatch got: not batched yet, looking for a
                     rider, or offered and waiting for an answer, and how many
                     riders turned the trip down.

Every number is computed here, once, in whole minutes, so the assistant can
repeat it and the output guardrail can check it (no arithmetic by the model).
"""

import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.session import transaction
from app.modules.delivery import tracking
from app.modules.delivery.config import get_config
from app.modules.delivery.dispatcher import free_riders
from app.modules.delivery.model import (
    AssignmentStatus,
    DeliveryBatchOrder,
    RiderAlert,
    RiderAssignment,
)
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.restaurants.model import Restaurant

WAITING = timedelta(minutes=5)
LIMIT = 20  # per list; the totals still count everything


def whole_minutes(delta: timedelta) -> int:
    return round(delta.total_seconds() / 60)


def late_by_minutes(trip, now: datetime) -> int | None:
    """How far past its promise a trip is, or will be by the estimate (whichever
    is later); None if it's on time. At least 1: "late by 0 minutes" reads oddly."""
    if not trip.running_late:
        return None
    expected = max(filter(None, [trip.eta_at, now]))
    return max(1, whole_minutes(expected - trip.deliver_by))


class ReportRider(BaseModel):
    rider_id: uuid.UUID
    rider_code: str | None  # QSR-1001
    name: str
    is_demo_fleet: bool


class NotReporting(ReportRider):
    minutes_since_update: int | None  # None: the app has never reported
    restaurant: str
    picked_up: bool
    stops_left: int


class RunningLate(ReportRider):
    restaurant: str
    late_by_minutes: int  # past the promised time: now, or by the estimate
    already_late: bool  # true: past the promise now; false: the estimate says it will be
    picked_up: bool
    stops_left: int
    promised_by: datetime


class WaitingOrder(BaseModel):
    order_id: uuid.UUID
    restaurant: str
    waiting_minutes: int  # since the kitchen marked it READY
    stage: Literal["not_batched", "looking_for_rider", "offered"]
    turned_down_by: int  # riders who said no to this trip, or gave it back


class AlertCounts(BaseModel):
    open: int  # open or being investigated
    still_happening: int
    by_kind: dict[str, int]


class RiderOpsReport(BaseModel):
    generated_at: datetime
    riders_on_delivery: int
    riders_free: int  # online, seen recently, nothing in hand: who dispatch can offer work to
    app_not_reporting: list[NotReporting]
    running_late: list[RunningLate]
    waiting_for_rider: list[WaitingOrder]
    waiting_for_rider_total: int
    open_alerts: AlertCounts
    needs_attention: int  # everything listed above, for a badge
    thresholds: dict[str, int]


def _rider(t) -> dict:
    return {"rider_id": t.user_id, "rider_code": t.rider_code, "name": t.name, "is_demo_fleet": t.is_demo_fleet}


def _waiting(db: Session, now: datetime) -> list[WaitingOrder]:
    ready_at = (
        select(func.max(OrderStatusEvent.created_at))
        .where(OrderStatusEvent.order_id == Order.id, OrderStatusEvent.to_status == OrderStatus.READY)
        .correlate(Order)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Order.id, Restaurant.name, ready_at.label("ready_at"))
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.status == OrderStatus.READY, Order.rider_id.is_(None), ready_at <= now - WAITING)
        .order_by(ready_at, Order.id)
    ).all()
    if not rows:
        return []
    ids = [r.id for r in rows]
    batch_of = dict(
        db.execute(
            select(DeliveryBatchOrder.order_id, DeliveryBatchOrder.batch_id).where(
                DeliveryBatchOrder.order_id.in_(ids), DeliveryBatchOrder.released_at.is_(None)
            )
        ).all()
    )
    offered: set[uuid.UUID] = set()
    turned_down: Counter[uuid.UUID] = Counter()
    if batch_of:
        for batch_id, status in db.execute(
            select(RiderAssignment.batch_id, RiderAssignment.status).where(
                RiderAssignment.batch_id.in_(set(batch_of.values()))
            )
        ).all():
            if status is AssignmentStatus.OFFERED:
                offered.add(batch_id)
            elif status in (AssignmentStatus.REJECTED, AssignmentStatus.CANCELLED):
                turned_down[batch_id] += 1
    out = []
    for r in rows:
        batch = batch_of.get(r.id)
        stage = "not_batched" if batch is None else "offered" if batch in offered else "looking_for_rider"
        out.append(
            WaitingOrder(
                order_id=r.id,
                restaurant=r.name,
                waiting_minutes=whole_minutes(now - r.ready_at),
                stage=stage,
                turned_down_by=turned_down[batch] if batch else 0,
            )
        )
    return out


def build(db: Session) -> RiderOpsReport:
    riders = tracking.active_riders(db)
    with transaction(db):
        now = db_now(db)
        free = len(free_riders(db, now, get_config(db)))
        waiting = _waiting(db, now)
        alert_rows = db.execute(
            select(RiderAlert.kind, RiderAlert.still_happening, func.count())
            .where(RiderAlert.status.in_(tracking.OPEN))
            .group_by(RiderAlert.kind, RiderAlert.still_happening)
        ).all()

    not_reporting, late = [], []
    for t in riders:
        trip = t.trip
        if trip is None:
            continue
        stops_left = sum(s.status is not OrderStatus.DELIVERED for s in trip.stops)
        if t.tracking_lost:
            not_reporting.append(
                NotReporting(
                    **_rider(t),
                    minutes_since_update=round(t.seconds_since_update / 60)
                    if t.seconds_since_update is not None
                    else None,
                    restaurant=trip.restaurant,
                    picked_up=trip.picked_up,
                    stops_left=stops_left,
                )
            )
        minutes_late = late_by_minutes(trip, now)
        if minutes_late is not None:
            late.append(
                RunningLate(
                    **_rider(t),
                    restaurant=trip.restaurant,
                    late_by_minutes=minutes_late,
                    already_late=now > trip.deliver_by,
                    picked_up=trip.picked_up,
                    stops_left=stops_left,
                    promised_by=trip.deliver_by,
                )
            )
    # Never heard from first, then the longest silence; the latest trip first.
    not_reporting.sort(key=lambda r: -1 if r.minutes_since_update is None else -r.minutes_since_update)
    late.sort(key=lambda r: -r.late_by_minutes)

    by_kind: Counter[str] = Counter()
    happening = 0
    for kind, still, n in alert_rows:
        by_kind[kind.value] += n
        happening += n if still else 0

    return RiderOpsReport(
        generated_at=now,
        riders_on_delivery=sum(t.trip is not None for t in riders),
        riders_free=free,
        app_not_reporting=not_reporting[:LIMIT],
        running_late=late[:LIMIT],
        waiting_for_rider=waiting[:LIMIT],
        waiting_for_rider_total=len(waiting),
        open_alerts=AlertCounts(open=sum(by_kind.values()), still_happening=happening, by_kind=dict(by_kind)),
        needs_attention=len(not_reporting) + len(late) + len(waiting),
        thresholds={
            "app_not_reporting_after_minutes": whole_minutes(tracking.GPS_GAP),
            "waiting_for_rider_after_minutes": whole_minutes(WAITING),
            "delayed_alert_after_minutes": whole_minutes(tracking.DELAYED_GRACE),
        },
    )
