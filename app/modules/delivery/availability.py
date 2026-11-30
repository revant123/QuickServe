"""Is this delivery slot AVAILABLE? The one place that decides.

The three factors, in the order the business ranks them:

  1. Riders (first): with this order added, can the online riders still
     deliver EVERY open order, including this one, inside its window? The
     planner batches the orders first (factor 3 is how riders go further),
     then hands batches to riders, most urgent first.
  2. Kitchen (second): does the restaurant still have room in this slot?
  3. Batching: not a gate of its own. It makes factor 1 pass more often, by
     letting one rider carry two compatible orders. It never adds kitchen room.

Customers get only {start, end, label, available}. The reason a slot is
unavailable stays here.

Two ways in:
  list_slots()  for the checkout page: cached in Redis for a few seconds,
                and the cache is cleared by every event that changes the answer
  book()        inside place_order's transaction: always computed fresh,
                under a lock, and the kitchen place is taken atomically
"""

import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import NotFound, SlotUnavailable
from app.core.metrics import after_commit
from app.core.redis import RedisError, get_redis
from app.modules.delivery import capacity
from app.modules.delivery.config import assumed_minutes, business_tz, get_config, rules
from app.modules.delivery.config import travel as make_travel
from app.modules.delivery.model import DispatchConfig
from app.modules.delivery.planning import Job, Travel, assign_riders, build_batches
from app.modules.delivery.slots import Slot, parse_requested, slot_containing, slots_between
from app.modules.delivery.supply import Snapshot, point, snapshot
from app.modules.discovery.ranking import eta_minutes
from app.modules.menu import repository as menu_repo
from app.modules.pricing import service as pricing
from app.modules.restaurants.model import Restaurant

log = logging.getLogger("quickserve.delivery")

# pg_advisory_xact_lock key: bookings check the rider plan one at a time.
# (Riders serve the whole city, so the lock is city-wide. A platform in many
# cities would lock per city or zone.)
BOOKING_LOCK = 18_001
NEW_ORDER = "new-order"
GEN_KEY = "slots:gen"


@dataclass
class SlotOption:
    start: datetime
    end: datetime
    label: str
    available: bool
    asap: bool


# ---------- The rider check (factor 1, with batching) ----------


def served_orders(jobs: list[Job], snap: Snapshot, cfg: DispatchConfig, travel: Travel) -> set:
    """Order ids the current riders can deliver on time, batching where it helps."""
    riders = snap.fresh_riders()
    if not riders or not jobs:
        return set()
    batches = build_batches(jobs, rules(cfg, max(r.capacity for r in riders)), travel)
    plan = assign_riders(batches, riders, travel, float(cfg.handover_minutes), assumed_minutes(cfg))
    return {job.order_id for i in plan.assigned for job in batches[i].jobs}


class RiderCheck:
    """Baseline first: what the riders can already deliver. A new order passes
    only if it gets delivered on time AND every order that was going to make
    it still does. An order that was already going to be late (riders went
    offline) doesn't block new ones, but it isn't allowed to push others out."""

    def __init__(self, snap: Snapshot, cfg: DispatchConfig, travel: Travel):
        self.snap, self.cfg, self.travel = snap, cfg, travel
        self.baseline = served_orders(snap.jobs, snap, cfg, travel) if cfg.enforce_rider_capacity else set()

    def ok(self, job: Job) -> bool:
        if not self.cfg.enforce_rider_capacity:
            return True
        if not self.snap.riders:
            return False  # nobody online: nothing to compute
        with_new = served_orders([*self.snap.jobs, job], self.snap, self.cfg, self.travel)
        return job.order_id in with_new and self.baseline <= with_new


def new_job(
    restaurant: Restaurant, lat: float, lng: float, slot: Slot, asap: bool, now: datetime, travel: Travel
) -> Job:
    """The order being considered, as the planner sees it (same rules as supply.job_for)."""
    pickup, drop = point(restaurant.latitude, restaurant.longitude), (float(lat), float(lng))
    ready = now + timedelta(minutes=restaurant.avg_prep_minutes)
    if not asap:
        ready = max(ready, slot.start - timedelta(minutes=travel(pickup, drop)))
    # ASAP: any arrival from now on is welcome (see supply.earliest_arrival).
    return Job(NEW_ORDER, restaurant.id, pickup, drop, ready, now if asap else slot.start, slot.end)


# ---------- Which slots exist for this order ----------


def earliest_slot(
    restaurant: Restaurant, distance_km, now: datetime, cfg: DispatchConfig, settings: Settings
) -> Slot | None:
    """The slot an ASAP order lands in: the one containing now + estimated delivery time."""
    eta = eta_minutes(restaurant.avg_prep_minutes, distance_km, settings)
    return slot_containing(now + timedelta(minutes=eta), cfg, business_tz(settings))


def _offered(restaurant, distance_km, now, cfg, settings) -> list[Slot]:
    first = earliest_slot(restaurant, distance_km, now, cfg, settings)
    horizon = now + timedelta(minutes=cfg.booking_horizon_minutes)
    if first is None or first.start >= horizon:
        return []  # outside service hours for longer than customers may book ahead
    return slots_between(first, horizon, cfg, business_tz(settings))


# ---------- Cache ----------


def _generation() -> str:
    try:
        return get_redis().get(GEN_KEY) or "0"
    except RedisError:
        return ""


def _bump() -> None:
    try:
        get_redis().incr(GEN_KEY)
    except RedisError:
        log.warning("could not clear the delivery slot cache (Redis down); entries expire on their own")


def invalidate(db: Session) -> None:
    """After this transaction commits, every cached slot list is stale.

    One counter instead of deleting keys: cache keys include the counter's
    value, so bumping it makes them all unreachable at once (they then expire
    on their TTL). Cheaper than finding every restaurant x location key.
    """
    after_commit(db, _bump)


def _cache_key(gen: str, restaurant_id: uuid.UUID, lat: float, lng: float) -> str:
    # 3 decimals of latitude ~ 110 m: neighbours share an entry, which is fine
    # for a list that's re-checked at booking anyway.
    return f"slots:v1:{gen}:{restaurant_id}:{lat:.3f}:{lng:.3f}"


def _read_cache(key: str) -> list[SlotOption] | None:
    try:
        raw = get_redis().get(key)
    except RedisError:
        return None
    if raw is None:
        return None
    return [
        SlotOption(
            datetime.fromisoformat(s["start"]), datetime.fromisoformat(s["end"]), s["label"], s["available"], s["asap"]
        )
        for s in json.loads(raw)
    ]


def _write_cache(key: str, options: list[SlotOption], ttl: int) -> None:
    payload = json.dumps([{**asdict(o), "start": o.start.isoformat(), "end": o.end.isoformat()} for o in options])
    try:
        get_redis().set(key, payload, ex=ttl)
    except RedisError:
        pass


# ---------- Public ----------


def compute(
    db: Session, restaurant: Restaurant, lat: float, lng: float, now: datetime, cfg: DispatchConfig, settings: Settings
) -> list[SlotOption]:
    conditions = pricing.conditions_for(db, restaurant, lat, lng, now, settings)  # raises if too far
    slots = _offered(restaurant, conditions.distance_km, now, cfg, settings)
    tz = business_tz(settings)
    labels = [s.label(tz) for s in slots]
    if not restaurant.is_open or not slots:
        return [
            SlotOption(s.start, s.end, lbl, False, i == 0) for i, (s, lbl) in enumerate(zip(slots, labels, strict=True))
        ]
    travel = make_travel(cfg, settings)
    check = RiderCheck(snapshot(db, now, cfg, travel), cfg, travel)
    room = capacity.has_room(db, restaurant, [s.start for s in slots], cfg)
    out = []
    for i, (slot, label) in enumerate(zip(slots, labels, strict=True)):
        asap = i == 0
        # Factor 1 first; factor 2 only if riders can do it.
        available = check.ok(new_job(restaurant, lat, lng, slot, asap, now, travel)) and room[slot.start]
        out.append(SlotOption(slot.start, slot.end, label, available, asap))
    return out


def list_slots(
    db: Session, restaurant_id: uuid.UUID, lat: float, lng: float, settings: Settings | None = None
) -> list[SlotOption]:
    """The checkout page's slot list. Read-only: books nothing."""
    settings = settings or get_settings()
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise NotFound("Restaurant not found")
    gen = _generation()
    key = _cache_key(gen, restaurant_id, lat, lng) if gen else None
    if key and (hit := _read_cache(key)) is not None:
        return hit
    options = compute(db, restaurant, lat, lng, menu_repo.db_now(db), get_config(db), settings)
    if key:
        _write_cache(key, options, settings.slot_cache_ttl_seconds)
    return options


def book(
    db: Session,
    restaurant: Restaurant,
    lat: float,
    lng: float,
    distance_km,
    requested_start: datetime | None,
    now: datetime,
    settings: Settings,
) -> tuple[Slot, bool]:
    """Inside place_order's transaction. Returns (slot, is_asap) or raises SlotUnavailable.

    1. Lock: bookings check riders one at a time, so two customers can't both
       be told "yes" for the last bit of rider time.
    2. Riders, computed fresh from the database (never from the cache).
    3. Kitchen: take the place atomically. If the order fails later in this
       transaction, the rollback gives it back.
    """
    cfg = get_config(db)
    tz = business_tz(settings)
    earliest = earliest_slot(restaurant, distance_km, now, cfg, settings)
    if earliest is None or earliest.start >= now + timedelta(minutes=cfg.booking_horizon_minutes):
        raise SlotUnavailable()
    if requested_start is None:
        slot, asap = earliest, True
    else:
        slot, asap = parse_requested(requested_start, earliest, cfg, tz, now), False
    db.execute(select(func.pg_advisory_xact_lock(BOOKING_LOCK)))
    if cfg.enforce_rider_capacity:
        # The lock is held, so `now` must be the moment after we got it.
        travel = make_travel(cfg, settings)
        check = RiderCheck(snapshot(db, now, cfg, travel), cfg, travel)
        if not check.ok(new_job(restaurant, lat, lng, slot, asap, now, travel)):
            raise SlotUnavailable()
    if not capacity.reserve(db, restaurant, slot.start, cfg):
        raise SlotUnavailable()
    invalidate(db)
    return slot, asap


def is_bookable(
    db: Session, restaurant_id: uuid.UUID, lat: float, lng: float, requested_start: datetime | None
) -> bool:
    """For the quote: the same answer the slot list gives (it may be cached)."""
    options = list_slots(db, restaurant_id, lat, lng)
    if requested_start is None:
        return bool(options) and options[0].available
    return any(o.start == requested_start and o.available for o in options)
