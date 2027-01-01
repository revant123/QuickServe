"""Dispatch: READY orders -> batches -> offered to riders -> accepted.

Batches are FINAL before any rider sees them. The order of work in one pass:

  1. expire offers nobody answered in time, and offers to riders whose app has
     gone silent (no Redis heartbeat for 30 s, presence.py)
  2. batch READY orders that have no batch yet (greedy insertion, planning.py).
     A batch is finalized when it's full, when its oldest order has waited the
     batching window (60-90 s), or when waiting any longer would break a
     delivery promise. Otherwise its orders wait for a partner, never longer.
  3. offer each waiting batch, most urgent first, to the nearest free online
     rider whose bag fits it and who hasn't already turned it down. A person
     within their pickup radius comes before the simulated demo fleet.

A batch can also be TAKEN from the rider's "orders near you" board
(nearby.py). That path and accept() share _hand_over(), so a batch is handed
to a rider in exactly one way, however they got it.

The pass runs in the worker every few seconds, and right after an order
becomes READY or a rider rejects / comes online.

Who can't collide, and why:
  - two dispatchers: pg_try_advisory_xact_lock lets one pass run; the other
    skips its turn instead of waiting.
  - one order, two batches: partial UNIQUE index on live batch membership.
  - one batch, two riders / one rider, two batches: partial UNIQUE indexes on
    live (OFFERED or ACCEPTED) assignments.
  - accept vs expiry: the accept is a conditional UPDATE (status = OFFERED and
    not past expires_at). Whichever commits first wins; the other changes nothing.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import exists, func, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import Conflict, InvalidTransition, NotFound
from app.core.logging import log_event
from app.core.tracing import tracer
from app.database.session import transaction
from app.modules.delivery import presence
from app.modules.delivery.availability import invalidate
from app.modules.delivery.config import assumed_minutes, get_config, road_km, rules
from app.modules.delivery.config import travel as make_travel
from app.modules.delivery.fleet_ids import fleet_users
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.planning import Batch, Job, build_batches, check_group
from app.modules.delivery.supply import LIVE, earliest_arrival, point
from app.modules.menu import repository as menu_repo
from app.modules.orders.dispatch import ACTIVE, publish_assigned, rider_pay_for
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.dispatch")

DISPATCH_LOCK = 18_002
# The reason on an offer that lapsed because a nearby rider took the batch from the board.
TAKEN = "Taken by a rider nearby"
WENT_SILENT = "Rider's app stopped responding"


@dataclass
class DispatchReport:
    ran: bool
    offers_expired: int = 0
    batches_created: int = 0
    offers_made: int = 0


def _live_membership():
    return exists().where(DeliveryBatchOrder.order_id == Order.id, DeliveryBatchOrder.released_at.is_(None))


def _live_assignment_for_batch():
    return exists().where(RiderAssignment.batch_id == DeliveryBatch.id, RiderAssignment.status.in_(LIVE))


def free_riders(db: Session, now: datetime, cfg) -> list[RiderProfile]:
    """Online, app open right now (presence.py), and not holding a live offer, a batch, or an old-style order."""
    has_live = exists().where(RiderAssignment.rider_id == RiderProfile.user_id, RiderAssignment.status.in_(LIVE))
    has_order = exists().where(Order.rider_id == RiderProfile.user_id, Order.status.in_(ACTIVE))
    riders = list(
        db.execute(
            select(RiderProfile)
            .join(User, User.id == RiderProfile.user_id)
            .where(
                User.role == Role.RIDER,
                RiderProfile.account_status == RiderAccountStatus.ACTIVE,  # pending/suspended riders get no work
                RiderProfile.is_online,
                RiderProfile.last_seen_at >= now - timedelta(minutes=cfg.rider_stale_minutes),
                ~has_live,
                ~has_order,
            )
        ).scalars()
    )
    gone = _silent(db, [p.user_id for p in riders])
    return [p for p in riders if p.user_id not in gone]


def _silent(db: Session, rider_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Riders with no heartbeat in the last 30 s. The simulated demo fleet has no
    phones to go quiet: it's exempt."""
    if not rider_ids:
        return set()
    return presence.silent(rider_ids) - set(db.execute(fleet_users()).scalars())


def _expire_offers(db: Session, now: datetime) -> int:
    timed_out = len(
        db.execute(
            update(RiderAssignment)
            .where(RiderAssignment.status == AssignmentStatus.OFFERED, RiderAssignment.expires_at < now)
            .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason="No answer in time")
            .returning(RiderAssignment.id)
        ).all()
    )
    # Don't wait out the clock for a phone that's off: the offer moves on now.
    # EXPIRED, not REJECTED, so they can be asked again once they're back.
    open_to = list(
        db.execute(select(RiderAssignment.rider_id).where(RiderAssignment.status == AssignmentStatus.OFFERED)).scalars()
    )
    gone = _silent(db, open_to)
    if not gone:
        return timed_out
    return timed_out + len(
        db.execute(
            update(RiderAssignment)
            .where(RiderAssignment.status == AssignmentStatus.OFFERED, RiderAssignment.rider_id.in_(gone))
            .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason=WENT_SILENT)
            .returning(RiderAssignment.id)
        ).all()
    )


def decision(
    batch: Batch, waited_seconds: float, cfg, rule_size: int, assumed: float, no_wait: bool
) -> tuple[bool, str]:
    """Finalize this batch now, or let its orders wait for a partner? With the
    reason, for the admin's batching preview."""
    if no_wait:
        return True, "dispatching now"
    if len(batch.jobs) >= rule_size:
        return True, "full"  # nothing to wait for
    if waited_seconds >= cfg.batching_window_seconds:
        return True, "waited the batching window"  # never hold food indefinitely
    # Slack: how late the food could leave and still make every promise, after
    # a rider rides over. If waiting out the window would eat it, go now.
    slack = min((job.deadline - eta).total_seconds() for job, eta in zip(batch.jobs, batch.etas, strict=True))
    if slack - assumed * 60 <= cfg.batching_window_seconds:
        return True, "a promise is too close to wait"
    return False, f"waiting up to {round(cfg.batching_window_seconds - waited_seconds)} s more for a partner"


def _decide(batch: Batch, waited_seconds: float, cfg, rule_size: int, assumed: float, no_wait: bool) -> bool:
    return decision(batch, waited_seconds, cfg, rule_size, assumed, no_wait)[0]


def job_for(order: Order, restaurant: Restaurant, now: datetime) -> Job:
    """A READY order as the planner sees it (dispatch, the batching preview and
    make_batch all build it here, so they agree)."""
    return Job(
        order_id=order.id,
        restaurant_id=restaurant.id,
        pickup=point(restaurant.latitude, restaurant.longitude),
        drop=point(order.delivery_latitude, order.delivery_longitude),
        ready_at=now,  # it's READY
        window_start=earliest_arrival(order),
        deadline=order.slot_end or order.created_at + timedelta(minutes=60),
    )


def online_capacity(db: Session, now: datetime, cfg) -> int | None:
    """The biggest bag among riders who could take work now (None: nobody online)."""
    return db.execute(
        select(func.max(RiderProfile.max_orders)).where(
            RiderProfile.account_status == RiderAccountStatus.ACTIVE,
            RiderProfile.is_online,
            RiderProfile.last_seen_at >= now - timedelta(minutes=cfg.rider_stale_minutes),
        )
    ).scalar_one_or_none()


def _save(db: Session, restaurant_id: uuid.UUID, batch: Batch) -> DeliveryBatch:
    row = DeliveryBatch(
        restaurant_id=restaurant_id,
        status=BatchStatus.PENDING,
        route_minutes=Decimal(str(round(batch.route_minutes, 1))),
        extra_minutes=Decimal(str(round(batch.extra_minutes, 1))),
        deliver_by=batch.deliver_by,
    )
    db.add(row)
    db.flush()
    for seq, (job, eta) in enumerate(zip(batch.jobs, batch.etas, strict=True), start=1):
        db.add(DeliveryBatchOrder(batch_id=row.id, order_id=job.order_id, sequence=seq, eta_at=eta))
    db.flush()
    return row


def _form_batches(
    db: Session, now: datetime, cfg, travel, max_capacity: int, no_wait: bool, only: uuid.UUID | None = None
) -> int:
    """only: batch just this restaurant's READY orders (a rider taking them from the board)."""
    ready_since = (
        select(OrderStatusEvent.order_id, func.max(OrderStatusEvent.created_at).label("at"))
        .where(OrderStatusEvent.to_status == OrderStatus.READY)
        .group_by(OrderStatusEvent.order_id)
        .subquery()
    )
    rows = db.execute(
        select(Order, Restaurant, ready_since.c.at)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .outerjoin(ready_since, ready_since.c.order_id == Order.id)
        .where(Order.status == OrderStatus.READY, Order.rider_id.is_(None), ~_live_membership())
        .where(Order.restaurant_id == only if only is not None else true())
        .order_by(Order.restaurant_id, Order.created_at)
        # Lock the orders being batched; another pass (if the lock were bypassed) skips them.
        .with_for_update(of=Order, skip_locked=True)
    ).all()
    if not rows:
        return 0
    rule = rules(cfg, max_capacity)
    assumed = assumed_minutes(cfg)
    by_restaurant: dict[uuid.UUID, list[Job]] = {}
    since: dict[uuid.UUID, datetime] = {}
    for order, restaurant, at in rows:
        if restaurant.latitude is None or order.delivery_latitude is None:
            continue
        by_restaurant.setdefault(restaurant.id, []).append(job_for(order, restaurant, now))
        since[order.id] = at or order.created_at
    created = 0
    for restaurant_id, jobs in by_restaurant.items():
        for batch in build_batches(jobs, rule, travel):
            waited = (now - min(since[j.order_id] for j in batch.jobs)).total_seconds()
            if not _decide(batch, waited, cfg, rule.max_batch_orders, assumed, no_wait):
                continue
            try:
                with db.begin_nested():  # a savepoint: one bad batch doesn't undo the pass
                    _save(db, restaurant_id, batch)
                created += 1
            except IntegrityError:
                # uq_delivery_batch_orders_one_live_batch: already batched elsewhere.
                log_event(log, logging.WARNING, "order already in a live batch", restaurant_id=restaurant_id)
    return created


def _make_offers(db: Session, now: datetime, cfg, travel) -> int:
    pending = (
        db.execute(
            select(DeliveryBatch)
            .where(DeliveryBatch.status == BatchStatus.PENDING, ~_live_assignment_for_batch())
            .order_by(DeliveryBatch.deliver_by)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    if not pending:
        return 0
    riders = free_riders(db, now, cfg)
    assumed = assumed_minutes(cfg)
    radius = float(cfg.rider_pickup_radius_km)
    fleet = set(db.execute(fleet_users()).scalars())
    made = 0
    for batch in pending:
        if not riders:
            break
        size = db.execute(
            select(func.count()).where(
                DeliveryBatchOrder.batch_id == batch.id, DeliveryBatchOrder.released_at.is_(None)
            )
        ).scalar_one()
        history = db.execute(
            select(RiderAssignment.rider_id, RiderAssignment.status).where(RiderAssignment.batch_id == batch.id)
        ).all()
        # A rider who said no (or gave it back) isn't asked again. One whose
        # offer merely lapsed (app in the background, went offline) can be, but
        # only after everyone who hasn't seen it yet.
        said_no = {r for r, st in history if st in (AssignmentStatus.REJECTED, AssignmentStatus.CANCELLED)}
        seen = {r for r, _ in history}
        restaurant = db.get(Restaurant, batch.restaurant_id)
        pickup = point(restaurant.latitude, restaurant.longitude)
        candidates = [p for p in riders if p.max_orders >= size and p.user_id not in said_no]
        if not candidates:
            continue

        def person_in_range(p, pickup=pickup) -> bool:
            if p.user_id in fleet or p.latitude is None:
                return False
            return road_km(point(p.latitude, p.longitude), pickup) <= radius

        chosen = min(
            candidates,
            key=lambda p, pickup=pickup: (
                p.user_id in seen,
                # a real person who said they're near this restaurant, before the demo fleet
                not person_in_range(p),
                # then nearest first; an unknown location counts as the assumed distance
                assumed if p.latitude is None else travel(point(p.latitude, p.longitude), pickup),
            ),
        )
        try:
            with db.begin_nested():
                db.add(
                    RiderAssignment(
                        rider_id=chosen.user_id,
                        batch_id=batch.id,
                        status=AssignmentStatus.OFFERED,
                        offered_at=now,
                        expires_at=now + timedelta(seconds=cfg.offer_timeout_seconds),
                    )
                )
                db.flush()
            made += 1
        except IntegrityError:
            pass  # the rider or the batch got a live assignment meanwhile
        riders.remove(chosen)
    return made


def run(
    db: Session, settings: Settings | None = None, now: datetime | None = None, no_wait: bool = False
) -> DispatchReport:
    """One dispatch pass. Safe to call from several processes at once.

    no_wait: finalize every batch now instead of letting orders wait for a
    partner (an admin's "dispatch now", and the demo seed)."""
    settings = settings or get_settings()
    with tracer.start_as_current_span("dispatch.pass") as span, transaction(db):
        if not db.execute(select(func.pg_try_advisory_xact_lock(DISPATCH_LOCK))).scalar_one():
            span.set_attribute("quickserve.dispatch.skipped", True)
            return DispatchReport(ran=False)
        now = now or menu_repo.db_now(db)
        cfg = get_config(db)
        travel = make_travel(cfg, settings)
        max_capacity = online_capacity(db, now, cfg)
        report = DispatchReport(ran=True)
        report.offers_expired = _expire_offers(db, now)
        report.batches_created = _form_batches(db, now, cfg, travel, max_capacity or cfg.max_batch_orders, no_wait)
        report.offers_made = _make_offers(db, now, cfg, travel)
        if report.offers_expired or report.batches_created or report.offers_made:
            invalidate(db)
        span.set_attributes(
            {
                "quickserve.dispatch.offers_expired": report.offers_expired,
                "quickserve.dispatch.batches_created": report.batches_created,
                "quickserve.dispatch.offers_made": report.offers_made,
            }
        )
    return report


def batch_now(db: Session, restaurant_id: uuid.UUID, bag: int, settings: Settings | None = None) -> int:
    """Batch one restaurant's READY orders right now, without waiting out the
    batching window, into trips that fit a bag of `bag` orders. For a rider who
    is taking those orders from the board: the batching rules still decide what
    goes together, it just happens now instead of in up to 75 s.

    Waits for a running pass (a blocking advisory lock, not the try-lock run()
    uses): the rider tapped a button and expects an answer, and a pass takes
    milliseconds. Makes no offers; the caller takes the trip."""
    settings = settings or get_settings()
    with transaction(db):
        db.execute(select(func.pg_advisory_xact_lock(DISPATCH_LOCK)))
        now = menu_repo.db_now(db)
        cfg = get_config(db)
        created = _form_batches(db, now, cfg, make_travel(cfg, settings), bag, no_wait=True, only=restaurant_id)
        if created:
            invalidate(db)
    return created


@dataclass
class MadeBatch:
    batch_id: uuid.UUID
    restaurant: str
    orders: int
    route_minutes: float
    extra_minutes: float


def make_batch(
    db: Session, order_ids: list[uuid.UUID], admin: User, reason: str, settings: Settings | None = None
) -> MadeBatch:
    """An admin groups specific READY orders into one trip (agentic AI, phase 5).

    Everything is checked again here, under the dispatch lock and row locks:
    every order must still be READY, have no rider and be in no batch, and the
    group must pass every planner rule (planning.check_group) with today's
    settings and the riders online now. Then it's saved exactly like a batch
    the dispatcher made, and offered to a rider straight away."""
    settings = settings or get_settings()
    with transaction(db):
        db.execute(select(func.pg_advisory_xact_lock(DISPATCH_LOCK)))
        now = menu_repo.db_now(db)
        cfg = get_config(db)
        rows = db.execute(
            select(Order, Restaurant)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(Order.id.in_(order_ids))
            .with_for_update(of=Order)
            .execution_options(populate_existing=True)
        ).all()
        if len(rows) != len(set(order_ids)):
            raise NotFound("Order not found")
        batched = set(
            db.execute(
                select(DeliveryBatchOrder.order_id).where(
                    DeliveryBatchOrder.order_id.in_(order_ids), DeliveryBatchOrder.released_at.is_(None)
                )
            ).scalars()
        )
        for order, restaurant in rows:
            short = "#" + str(order.id)[:8]
            if order.status is not OrderStatus.READY or order.rider_id is not None:
                raise Conflict(f"{short} isn't waiting for a rider any more ({order.status.value.lower()}).")
            if order.id in batched:
                raise Conflict(f"{short} is already in a batch.")
            if restaurant.latitude is None or order.delivery_latitude is None:
                raise Conflict(f"{short} has no location, so it can't be batched.")
        check = check_group(
            [job_for(o, r, now) for o, r in rows],
            rules(cfg, online_capacity(db, now, cfg) or cfg.max_batch_orders),
            make_travel(cfg, settings),
        )
        if not check.ok:
            raise Conflict("Not possible now: " + next(c.detail for c in check.checks if not c.ok))
        row = _save(db, rows[0][1].id, check.best)
        made = MadeBatch(row.id, rows[0][1].name, len(rows), check.best.route_minutes, check.best.extra_minutes)
        invalidate(db)
    log_event(log, logging.INFO, "batch made by an admin", batch_id=made.batch_id, by=admin.id, reason=reason[:100])
    kick(db)  # offer it now
    return made


def kick(db: Session) -> None:
    """Run a pass right now, after an event (order READY, rider free). Best effort:
    the worker's periodic pass is the safety net, so a failure here is only logged."""
    try:
        run(db)
    except Exception:
        log.exception("dispatch pass after an event failed; the worker will retry")


# ---------- The rider's side ----------


def _offer_for(db: Session, assignment_id: uuid.UUID, rider: User) -> RiderAssignment:
    a = db.get(RiderAssignment, assignment_id, populate_existing=True)
    if a is None or a.rider_id != rider.id:
        raise NotFound("Offer not found")
    return a


def _hand_over(db: Session, batch: DeliveryBatch, rider: User, now: datetime, settings: Settings) -> list[Order]:
    """The batch is the rider's: every order in it gets the rider and their pay.
    Inside the caller's transaction, with the rider's assignment already ACCEPTED."""
    batch.status = BatchStatus.ASSIGNED
    orders = (
        db.execute(
            select(Order)
            .join(DeliveryBatchOrder, DeliveryBatchOrder.order_id == Order.id)
            .where(DeliveryBatchOrder.batch_id == batch.id, DeliveryBatchOrder.released_at.is_(None))
            .order_by(Order.id)
            .with_for_update(of=Order)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    for order in orders:
        if order.rider_id is not None:
            raise Conflict("This delivery has been given to someone else")
        order.rider_id = rider.id
        order.rider_assigned_at = now
        order.rider_pay = rider_pay_for(order.distance_km, settings)
        publish_assigned(db, order, rider)
    invalidate(db)
    return orders


def accept(db: Session, assignment_id: uuid.UUID, rider: User, settings: Settings | None = None) -> RiderAssignment:
    settings = settings or get_settings()
    with transaction(db):
        now = menu_repo.db_now(db)
        won = db.execute(
            update(RiderAssignment)
            .where(
                RiderAssignment.id == assignment_id,
                RiderAssignment.rider_id == rider.id,
                RiderAssignment.status == AssignmentStatus.OFFERED,
                RiderAssignment.expires_at >= now,
            )
            .values(status=AssignmentStatus.ACCEPTED, accepted_at=now, responded_at=now)
            .returning(RiderAssignment.batch_id)
        ).scalar_one_or_none()
        if won is None:
            a = _offer_for(db, assignment_id, rider)
            if a.status is AssignmentStatus.ACCEPTED:
                raise Conflict("You've already accepted this delivery")
            if a.reason == TAKEN:
                raise Conflict("Another rider nearby took this delivery first")
            raise Conflict("This offer has expired")
        batch = db.execute(select(DeliveryBatch).where(DeliveryBatch.id == won).with_for_update()).scalar_one()
        orders = _hand_over(db, batch, rider, now, settings)
        assignment = db.get(RiderAssignment, assignment_id)
    log_event(log, logging.INFO, "batch accepted", batch_id=batch.id, orders=len(orders))
    return assignment


def reject(db: Session, assignment_id: uuid.UUID, rider: User, reason: str | None = None) -> RiderAssignment:
    with transaction(db):
        now = menu_repo.db_now(db)
        done = db.execute(
            update(RiderAssignment)
            .where(
                RiderAssignment.id == assignment_id,
                RiderAssignment.rider_id == rider.id,
                RiderAssignment.status == AssignmentStatus.OFFERED,
            )
            .values(status=AssignmentStatus.REJECTED, responded_at=now, reason=reason)
            .returning(RiderAssignment.id)
        ).scalar_one_or_none()
        if done is None:
            _offer_for(db, assignment_id, rider)
            raise Conflict("This offer is no longer open")
        invalidate(db)
        assignment = db.get(RiderAssignment, assignment_id)
    kick(db)  # offer it to the next rider straight away
    return assignment


def _accepted(db: Session, rider_id: uuid.UUID) -> RiderAssignment | None:
    return db.execute(
        select(RiderAssignment)
        .where(RiderAssignment.rider_id == rider_id, RiderAssignment.status == AssignmentStatus.ACCEPTED)
        .with_for_update()
    ).scalar_one_or_none()


def _release(db: Session, a: RiderAssignment, reason: str, picked_up: str) -> list[Order]:
    """Undo a hand-over, inside the caller's transaction: the batch waits for a
    rider again and its orders lose this rider. Only before pickup: once any
    food is on the bike, it's that rider's to deliver (`picked_up` says so).
    The assignment becomes CANCELLED, which the dispatcher treats like a "no":
    this rider isn't offered the batch again."""
    orders = (
        db.execute(
            select(Order)
            .join(DeliveryBatchOrder, DeliveryBatchOrder.order_id == Order.id)
            .where(DeliveryBatchOrder.batch_id == a.batch_id, DeliveryBatchOrder.released_at.is_(None))
            .with_for_update(of=Order)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if any(o.status is not OrderStatus.READY for o in orders):
        raise InvalidTransition(picked_up)
    now = menu_repo.db_now(db)
    a.status, a.responded_at, a.reason = AssignmentStatus.CANCELLED, now, reason[:200]
    db.execute(update(DeliveryBatch).where(DeliveryBatch.id == a.batch_id).values(status=BatchStatus.PENDING))
    for o in orders:
        o.rider_id, o.rider_assigned_at, o.rider_pay = None, None, None
    invalidate(db)
    return orders


def give_back(db: Session, rider: User) -> None:
    """The rider can't do the batch they accepted (a flat tyre)."""
    with transaction(db):
        a = _accepted(db, rider.id)
        if a is None:
            raise NotFound("You have no delivery to give back")
        _release(db, a, "Given back by the rider", "You've picked this up; it has to be delivered")
    kick(db)


@dataclass
class TakenBack:
    batch_id: uuid.UUID
    restaurant: str
    orders: int


def take_back(db: Session, rider_id: uuid.UUID, admin: User, reason: str) -> TakenBack:
    """An admin takes a rider's trip back so the dispatcher offers it to someone
    else (the rider's app has gone quiet, or they're stuck). The same rule as
    give_back: only before pickup. The admin and the reason are logged, and
    the reason stays on the assignment. Not automatic, ever: the Rider
    Operations assistant can only ask for this, and an admin confirms it."""
    with transaction(db):
        a = _accepted(db, rider_id)
        if a is None:
            raise Conflict("This rider has no trip in hand right now")
        restaurant = db.execute(
            select(Restaurant.name)
            .join(DeliveryBatch, DeliveryBatch.restaurant_id == Restaurant.id)
            .where(DeliveryBatch.id == a.batch_id)
        ).scalar_one()
        orders = _release(
            db,
            a,
            f"Taken back by an admin: {reason}",
            "The food has already been picked up, so this trip can't be moved; it has to be delivered",
        )
        batch_id = a.batch_id
    log_event(log, logging.INFO, "trip taken back", batch_id=batch_id, rider_id=rider_id, by=admin.id)
    kick(db)  # offer it to the next rider straight away
    return TakenBack(batch_id=batch_id, restaurant=restaurant, orders=len(orders))


def on_delivered(db: Session, order: Order) -> None:
    """Inside the DELIVERED transaction: if that was the batch's last door,
    the batch and the rider's assignment are complete and the rider is free."""
    from app.modules.delivery import tracking  # tracking imports dispatcher's neighbours; keep it lazy

    tracking.check_completion(db, order)
    membership = db.execute(
        select(DeliveryBatchOrder).where(
            DeliveryBatchOrder.order_id == order.id, DeliveryBatchOrder.released_at.is_(None)
        )
    ).scalar_one_or_none()
    if membership is None:
        return  # an order from before Phase 18
    others_left = db.execute(
        select(func.count())
        .select_from(DeliveryBatchOrder)
        .join(Order, Order.id == DeliveryBatchOrder.order_id)
        .where(
            DeliveryBatchOrder.batch_id == membership.batch_id,
            DeliveryBatchOrder.released_at.is_(None),
            Order.id != order.id,
            Order.status != OrderStatus.DELIVERED,
        )
    ).scalar_one()
    if others_left:
        return
    db.execute(
        update(DeliveryBatch).where(DeliveryBatch.id == membership.batch_id).values(status=BatchStatus.COMPLETED)
    )
    db.execute(
        update(RiderAssignment)
        .where(RiderAssignment.batch_id == membership.batch_id, RiderAssignment.status == AssignmentStatus.ACCEPTED)
        .values(status=AssignmentStatus.COMPLETED, completed_at=func.now())
    )
