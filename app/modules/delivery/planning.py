"""The two algorithms behind slot availability and dispatch. Pure functions:
no database, no clock, so every rule is tested with plain numbers.

1. build_batches(): greedy insertion. Group READY (or, for planning, expected)
   orders of ONE restaurant into batches of at most max_batch_orders, only when
   every customer still gets the food inside the window they were promised.
2. assign_riders(): give each batch, most urgent first, to the rider who can
   finish it earliest without breaking any promise. A batch no rider can do
   in time is "unserved".

Availability asks: "if this order were added, would every batch, including
the new order's, still be served?" Dispatch uses the same two functions on
the real READY orders.

Travel time: estimated road distance (straight line x detour factor, as the
pricing module does) at the configured city speed. Real platforms ask a
routing engine; the functions take `travel` as a parameter so one can be
plugged in.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import combinations, permutations

from app.modules.pricing.geo import straight_line_km

Point = tuple[float, float]
Travel = Callable[[Point, Point], float]  # minutes


def make_travel(speed_kmph: Decimal | float, detour: Decimal | float) -> Travel:
    """Minutes between two points: straight line x detour factor, at the city speed."""
    speed, factor = float(speed_kmph), float(detour)

    def travel(a: Point, b: Point) -> float:
        return straight_line_km(a[0], a[1], b[0], b[1]) * factor / speed * 60

    return travel


@dataclass(frozen=True)
class Job:
    """One order as the planner sees it."""

    order_id: object
    restaurant_id: object
    pickup: Point  # the restaurant
    drop: Point  # the customer
    ready_at: datetime  # earliest pickup (food packed)
    window_start: datetime  # earliest welcome arrival (ASAP orders: when ordered)
    deadline: datetime  # promised: at the door by this time


@dataclass
class Batch:
    jobs: list[Job]  # in stop order
    pickup_at: datetime
    etas: list[datetime]
    route_minutes: float  # pickup -> last door
    extra_minutes: float = 0.0  # how much later the most-delayed order arrives than alone

    @property
    def deliver_by(self) -> datetime:
        return min(j.deadline for j in self.jobs)

    @property
    def restaurant_id(self):
        return self.jobs[0].restaurant_id

    @property
    def ready_at(self) -> datetime:
        return max(j.ready_at for j in self.jobs)


@dataclass
class Rules:
    max_batch_orders: int
    batch_radius_km: float
    max_extra_minutes: float
    max_route_minutes: float
    handover_minutes: float


def route(seq: Sequence[Job], pickup_at: datetime, travel: Travel, handover: float) -> tuple[list[datetime], float]:
    """Arrival time at each door, in order, and the minutes from pickup to the last door."""
    t, pos, etas = pickup_at, seq[0].pickup, []
    for job in seq:
        t = t + timedelta(minutes=travel(pos, job.drop))
        etas.append(t)
        t = t + timedelta(minutes=handover)
        pos = job.drop
    return etas, (etas[-1] - pickup_at).total_seconds() / 60


def _on_time(seq: Sequence[Job], etas: Sequence[datetime]) -> bool:
    return all(eta <= job.deadline for job, eta in zip(seq, etas, strict=True))


def _windows_overlap(a: Job, b: Job) -> bool:
    return a.window_start < b.deadline and b.window_start < a.deadline


def solo(job: Job, travel: Travel, handover: float, pickup_at: datetime | None = None) -> Batch:
    pickup_at = pickup_at or job.ready_at
    etas, minutes = route([job], pickup_at, travel, handover)
    return Batch([job], pickup_at, etas, minutes)


@dataclass
class Evaluation:
    """One stop order, measured against the route rules."""

    seq: list[Job]
    etas: list[datetime]
    route_minutes: float
    extra_minutes: float  # the most-delayed customer, compared with getting their order alone
    minutes_late: list[float]  # per stop: past its promise (0 or less is on time)


def evaluate(seq: Sequence[Job], pickup_at: datetime, rules: Rules, travel: Travel) -> Evaluation:
    etas, minutes = route(seq, pickup_at, travel, rules.handover_minutes)
    # Each customer's delay compared with getting their order alone, from the same pickup.
    alone = {j.order_id: route([j], pickup_at, travel, rules.handover_minutes)[0][0] for j in seq}
    extra = max((eta - alone[j.order_id]).total_seconds() / 60 for j, eta in zip(seq, etas, strict=True))
    late = [(eta - j.deadline).total_seconds() / 60 for j, eta in zip(seq, etas, strict=True)]
    return Evaluation(list(seq), etas, minutes, extra, late)


def fits(ev: Evaluation, rules: Rules) -> bool:
    """The route rules: short enough, every promise kept, nobody waits too much longer."""
    return (
        ev.route_minutes <= rules.max_route_minutes
        and all(late <= 0 for late in ev.minutes_late)
        and ev.extra_minutes <= rules.max_extra_minutes
    )


def try_insert(batch: Batch, job: Job, rules: Rules, travel: Travel) -> Batch | None:
    """The best way to add `job` to `batch`, or None if any rule would break."""
    if len(batch.jobs) >= rules.max_batch_orders or job.restaurant_id != batch.restaurant_id:
        return None
    # Close to EVERY drop already in the batch (not just "close to the restaurant").
    if any(straight_line_km(*j.drop, *job.drop) > rules.batch_radius_km for j in batch.jobs):
        return None
    if not all(_windows_overlap(j, job) for j in batch.jobs):
        return None
    pickup_at = max(batch.ready_at, job.ready_at)
    best: Batch | None = None
    for pos in range(len(batch.jobs) + 1):  # every place the new stop could go
        ev = evaluate([*batch.jobs[:pos], job, *batch.jobs[pos:]], pickup_at, rules, travel)
        if fits(ev, rules) and (best is None or ev.route_minutes < best.route_minutes):
            best = Batch(ev.seq, pickup_at, ev.etas, ev.route_minutes, ev.extra_minutes)
    return best


def build_batches(jobs: Sequence[Job], rules: Rules, travel: Travel) -> list[Batch]:
    """Greedy insertion, restaurant by restaurant, most urgent order first.

    Start a batch with the earliest-deadline order; offer it the other orders
    (also by deadline); keep each one only if every rule still holds. An order
    that doesn't fit stays free for the next batch. Never forces anything.
    """
    out: list[Batch] = []
    free = sorted(jobs, key=lambda j: (j.deadline, j.ready_at))
    while free:
        seed = free.pop(0)
        batch = solo(seed, travel, rules.handover_minutes)
        for job in list(free):
            bigger = try_insert(batch, job, rules, travel)
            if bigger is not None:
                batch = bigger
                free.remove(job)
        out.append(batch)
    return out


@dataclass
class RiderState:
    rider_id: object
    position: Point | None  # None: unknown, assume `assumed_minutes` from any restaurant
    free_at: datetime
    capacity: int
    jobs_done: list = field(default_factory=list)


@dataclass
class Plan:
    assigned: dict[int, object]  # batch index -> rider id
    unserved: list[int]  # batch indexes no rider can deliver in time


def assign_riders(
    batches: Sequence[Batch], riders: Sequence[RiderState], travel: Travel, handover: float, assumed_minutes: float
) -> Plan:
    """Most urgent batch first; for each, the rider who finishes it earliest
    while keeping every promise. A rider's time and position carry over, so a
    rider can do several batches in a row if the windows allow."""
    plan = Plan({}, [])
    order = sorted(range(len(batches)), key=lambda i: (batches[i].deliver_by, i))
    for i in order:
        b = batches[i]
        best: tuple[datetime, RiderState, list[datetime], datetime] | None = None
        for r in riders:
            if r.capacity < len(b.jobs):
                continue
            to_restaurant = assumed_minutes if r.position is None else travel(r.position, b.jobs[0].pickup)
            pickup_at = max(r.free_at + timedelta(minutes=to_restaurant), b.ready_at)
            etas, _ = route(b.jobs, pickup_at, travel, handover)
            if not _on_time(b.jobs, etas):
                continue
            finish = etas[-1] + timedelta(minutes=handover)
            if best is None or finish < best[0]:
                best = (finish, r, etas, pickup_at)
        if best is None:
            plan.unserved.append(i)
            continue
        finish, r, _, _ = best
        r.free_at, r.position = finish, b.jobs[-1].drop
        plan.assigned[i] = r.rider_id
    return plan


# ---------- Checking a proposed grouping, rule by rule (agentic AI, phase 5) ----------


@dataclass
class RuleCheck:
    rule: str  # one_restaurant, size, close_together, windows_overlap, route_length, on_time, extra_wait
    ok: bool
    detail: str  # a sentence with the numbers, for a person


@dataclass
class GroupCheck:
    ok: bool
    checks: list[RuleCheck]
    best: Batch | None  # the stop order that keeps every rule, shortest route first


def _short(job: Job) -> str:
    return "#" + str(job.order_id)[:8]


def check_group(jobs: Sequence[Job], rules: Rules, travel: Travel) -> GroupCheck:
    """Could these orders go out as ONE trip? Every rule the planner applies,
    each with its numbers, so a person (or the assistant) can see why.

    Same rules and the same arithmetic as try_insert (evaluate, fits). One
    difference: the planner builds batches greedily, so it may never try a
    particular grouping; this tries every stop order of exactly these orders
    (at most 4! = 24), so it accepts a grouping only if some route keeps every
    promise, and never one the rules forbid."""
    jobs = list(jobs)
    n = len(jobs)
    checks: list[RuleCheck] = []
    one_place = len({j.restaurant_id for j in jobs}) == 1
    checks.append(
        RuleCheck(
            "one_restaurant",
            one_place,
            "All from the same restaurant."
            if one_place
            else "The orders are from different restaurants; a trip has one pickup.",
        )
    )
    size_ok = 2 <= n <= rules.max_batch_orders
    checks.append(
        RuleCheck(
            "size",
            size_ok,
            f"{n} orders; a trip can carry at most {rules.max_batch_orders}"
            + ("." if size_ok else (" (a batch needs at least 2)." if n < 2 else ".")),
        )
    )
    if n >= 2:
        (a, b), km = max(
            ((pair, straight_line_km(*pair[0].drop, *pair[1].drop)) for pair in combinations(jobs, 2)),
            key=lambda x: x[1],
        )
        close = km <= rules.batch_radius_km
        checks.append(
            RuleCheck(
                "close_together",
                close,
                f"The farthest two doors ({_short(a)}, {_short(b)}) are {km:.2f} km apart; the limit is "
                f"{rules.batch_radius_km:g} km.",
            )
        )
        clash = next(((x, y) for x, y in combinations(jobs, 2) if not _windows_overlap(x, y)), None)
        checks.append(
            RuleCheck(
                "windows_overlap",
                clash is None,
                "Every customer's delivery window overlaps the others'."
                if clash is None
                else f"{_short(clash[0])} and {_short(clash[1])} want their food at times that don't overlap.",
            )
        )
    if not one_place or n < 2 or n > 5:
        return GroupCheck(all(c.ok for c in checks), checks, None)

    pickup_at = max(j.ready_at for j in jobs)
    evals = [evaluate(seq, pickup_at, rules, travel) for seq in permutations(jobs)]
    good = [ev for ev in evals if fits(ev, rules)]

    def broken(ev: Evaluation) -> int:
        return (
            (ev.route_minutes > rules.max_route_minutes)
            + any(late > 0 for late in ev.minutes_late)
            + (ev.extra_minutes > rules.max_extra_minutes)
        )

    ev = min(good, key=lambda e: e.route_minutes) if good else min(evals, key=lambda e: (broken(e), e.route_minutes))
    worst = max(range(n), key=lambda i: ev.minutes_late[i])
    checks.append(
        RuleCheck(
            "route_length",
            ev.route_minutes <= rules.max_route_minutes,
            f"The best stop order takes {ev.route_minutes:.1f} min from pickup to the last door; the limit is "
            f"{rules.max_route_minutes:g} min.",
        )
    )
    on_time = all(late <= 0 for late in ev.minutes_late)
    checks.append(
        RuleCheck(
            "on_time",
            on_time,
            f"Every order arrives by its promised time; the closest is {-ev.minutes_late[worst]:.1f} min early."
            if on_time
            else f"{_short(ev.seq[worst])} would arrive {ev.minutes_late[worst]:.1f} min after its promised time.",
        )
    )
    checks.append(
        RuleCheck(
            "extra_wait",
            ev.extra_minutes <= rules.max_extra_minutes,
            f"The most-delayed customer waits {ev.extra_minutes:.1f} min longer than with their own rider; the limit "
            f"is {rules.max_extra_minutes:g} min.",
        )
    )
    ok = all(c.ok for c in checks)
    best = Batch(ev.seq, pickup_at, ev.etas, ev.route_minutes, ev.extra_minutes) if ok else None
    return GroupCheck(ok, checks, best)
