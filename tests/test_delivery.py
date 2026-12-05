"""Phase 18: delivery slots, batching before assignment, kitchen capacity.

The numbered tests are the 18 scenarios from the brief (README, "Testing").
Distances: the restaurant is in Sector 17; A and B are ~1 km away and ~0.3 km
from each other; C is ~1.1 km away in another direction, ~1.9 km from A and B
(beyond the 1.5 km batching radius); FAR is 5 km away (6.25 km by road).
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import SLOT_UNAVAILABLE_MESSAGE, Conflict, InvalidTransition, NotFound, SlotUnavailable
from app.database.session import SessionLocal
from app.modules.delivery import availability, capacity, dispatcher, riders
from app.modules.delivery.config import get_config, rules
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RestaurantSlotCapacity,
    RiderAssignment,
)
from app.modules.delivery.planning import Job, RiderState, assign_riders, build_batches, make_travel, try_insert
from app.modules.delivery.schema import RiderStatusIn
from app.modules.menu import repository as menu_repo
from app.modules.notifications.templates import messages_for
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.schema import GeoPoint
from app.modules.orders.service import cancel, change_status, get_order, place_order, run_timeouts
from app.modules.outbox.model import OutboxEvent
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.users.model import Role
from tests.conftest import TEST_PASSWORD, set_dispatch
from tests.helpers import AT_RESTAURANT, give_to, order_payload

A = GeoPoint(lat=30.7333, lng=76.7794)
B = GeoPoint(lat=30.7340, lng=76.7760)
C = GeoPoint(lat=30.7480, lng=76.7900)
FAR = GeoPoint(lat=30.7848, lng=76.7827)
T0 = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)  # for the pure planner tests


def strict(**overrides):
    """Production behaviour: riders checked, a real kitchen limit, a batching window."""
    set_dispatch(
        **{"enforce_rider_capacity": True, "default_kitchen_capacity": 10, "batching_window_seconds": 75, **overrides}
    )


@pytest.fixture
def dish(make_item):
    return make_item("Dal Makhani", "240.00", stock=None, track_stock=False)


@pytest.fixture
def new_rider(db, make_user):
    def _new(at: GeoPoint | None = AT_RESTAURANT, max_orders=2, online=True):
        r = make_user(Role.RIDER)
        profile = riders.profile_for(db, r)
        profile.max_orders = max_orders
        db.commit()
        if online:
            riders.set_status(db, r, RiderStatusIn(online=True, location=at))
        return r

    return _new


@pytest.fixture
def order(db, restaurant, dish, make_user):
    def _order(at: GeoPoint = A, slot=None, who=None, paid=True):
        who = who or make_user()
        data = order_payload(restaurant, (dish, 1), location=at).model_copy(update={"delivery_slot_start": slot})
        o = place_order(db, data, who)
        if paid:
            pay(db, o.id, f"key-{o.id}", SimulatedOutcome.success, who)
        db.refresh(o)
        return o

    return _order


@pytest.fixture
def ready(db, order, owner):
    def _ready(**kw):
        o = order(**kw)
        for status in (S.ACCEPTED, S.PREPARING, S.READY):
            change_status(db, o.id, status, owner)
        return db.get(Order, o.id, populate_existing=True)

    return _ready


def slots_for(db, restaurant, at: GeoPoint = A):
    return availability.list_slots(db, restaurant.id, at.lat, at.lng)


def booked(db, restaurant) -> int:
    db.expire_all()
    return db.execute(
        select(func.coalesce(func.sum(RestaurantSlotCapacity.booked_orders), 0)).where(
            RestaurantSlotCapacity.restaurant_id == restaurant.id
        )
    ).scalar_one()


def live_batches(db):
    db.expire_all()
    rows = db.execute(
        select(DeliveryBatchOrder.batch_id, DeliveryBatchOrder.order_id).where(DeliveryBatchOrder.released_at.is_(None))
    ).all()
    out: dict = {}
    for batch_id, order_id in rows:
        out.setdefault(batch_id, set()).add(order_id)
    return out


def offers(db):
    db.expire_all()
    return db.execute(select(RiderAssignment).where(RiderAssignment.status == AssignmentStatus.OFFERED)).scalars().all()


def backdate_ready(db, *orders, seconds=120):
    """Pretend these orders have been READY for a while (past the batching window)."""
    db.execute(
        text(
            "UPDATE order_status_events SET created_at = created_at - make_interval(secs => :s)"
            " WHERE to_status = 'READY' AND order_id = ANY(:ids)"
        ),
        {"s": seconds, "ids": [o.id for o in orders]},
    )
    db.commit()


def _run_concurrently(n, fn):
    barrier = threading.Barrier(n)

    def worker(i):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(worker, range(n)))


# ======================= The pure planner (no database) =======================

travel = make_travel(D("20"), D("1.25"))
REST = (30.7398, 76.7827)
RULES = rules(
    type(
        "Cfg",
        (),
        dict(max_batch_orders=2, batch_radius_km=1.5, max_extra_minutes=8, max_route_minutes=45, handover_minutes=3),
    )()
)


def job(name, drop: GeoPoint, deadline_min=40, ready_min=0, restaurant="r1"):
    return Job(
        name,
        restaurant,
        REST,
        (drop.lat, drop.lng),
        T0 + timedelta(minutes=ready_min),
        T0,
        T0 + timedelta(minutes=deadline_min),
    )


def test_the_briefs_example_a_and_b_together_c_alone():
    """A 1 km and B 1.1 km out, close to each other; C in another direction."""
    batches = build_batches([job("A", A), job("B", B), job("C", C)], RULES, travel)
    assert sorted(sorted(j.order_id for j in b.jobs) for b in batches) == [["A", "B"], ["C"]]
    ab = next(b for b in batches if len(b.jobs) == 2)
    assert all(eta <= j.deadline for j, eta in zip(ab.jobs, ab.etas, strict=True))
    assert 0 < ab.extra_minutes <= 8 and ab.route_minutes <= 45


def test_closeness_to_the_restaurant_alone_doesnt_make_a_batch():
    """Two doors both ~1 km from the restaurant, but on opposite sides: no batch."""
    north = GeoPoint(lat=30.7463, lng=76.7860)
    assert [len(b.jobs) for b in build_batches([job("A", A), job("N", north)], RULES, travel)] == [1, 1]


def test_every_stop_order_is_tried_and_the_shortest_on_time_one_wins():
    two = build_batches([job("B", B), job("A", A)], RULES, travel)[0]
    etas = dict(zip([j.order_id for j in two.jobs], two.etas, strict=True))
    # A is nearer the restaurant, so the best route drops A first, whichever came first.
    assert [j.order_id for j in two.jobs] == ["A", "B"] and etas["A"] < etas["B"]


def test_6_batching_never_breaks_a_delivery_promise():
    """B alone arrives in ~3.4 min. With a 4-minute promise there's no time to drop A first,
    and A's 3-minute promise can't wait for B: they go separately."""
    tight_b = job("B", B, deadline_min=4)
    tight_a = job("A", A, deadline_min=3.5)
    assert try_insert(build_batches([tight_b], RULES, travel)[0], tight_a, RULES, travel) is None
    assert [len(b.jobs) for b in build_batches([tight_a, tight_b], RULES, travel)] == [1, 1]
    # Windows that don't overlap (a lunch slot and a dinner slot) never share a rider either.
    dinner = Job("D", "r1", REST, (B.lat, B.lng), T0, T0 + timedelta(hours=5), T0 + timedelta(hours=5, minutes=30))
    assert try_insert(build_batches([job("A", A)], RULES, travel)[0], dinner, RULES, travel) is None


def test_extra_time_tolerance_and_route_limit_are_respected():
    strict_rules = rules(
        type(
            "Cfg",
            (),
            dict(
                max_batch_orders=2, batch_radius_km=1.5, max_extra_minutes=1, max_route_minutes=45, handover_minutes=3
            ),
        )()
    )
    assert [len(b.jobs) for b in build_batches([job("A", A), job("B", B)], strict_rules, travel)] == [1, 1]
    short_route = rules(
        type(
            "Cfg",
            (),
            dict(max_batch_orders=2, batch_radius_km=1.5, max_extra_minutes=8, max_route_minutes=5, handover_minutes=3),
        )()
    )
    assert [len(b.jobs) for b in build_batches([job("A", A), job("B", B)], short_route, travel)] == [1, 1]


def test_asap_orders_either_side_of_a_slot_boundary_still_share_a_rider():
    """A ordered at 12:02 is promised by 12:30; B, a little further, lands in the
    12:30-13:00 slot. Both said "as soon as possible", so arriving early is fine
    for B and they can be batched. (Found by CI at 12:02 IST: the test above
    them once assumed both always land in one slot.)"""
    from types import SimpleNamespace

    from app.modules.delivery.supply import earliest_arrival

    asap = SimpleNamespace(is_asap=True, created_at=T0, slot_start=T0 + timedelta(minutes=28))
    later = SimpleNamespace(is_asap=False, created_at=T0, slot_start=T0 + timedelta(hours=2))
    assert earliest_arrival(asap) == T0 and earliest_arrival(later) == T0 + timedelta(hours=2)
    a = Job("A", "r1", REST, (A.lat, A.lng), T0, T0, T0 + timedelta(minutes=30))
    b = Job("B", "r1", REST, (B.lat, B.lng), T0, T0, T0 + timedelta(minutes=60))
    assert [len(x.jobs) for x in build_batches([a, b], RULES, travel)] == [2]


def test_other_restaurants_orders_are_never_batched_together():
    assert [len(b.jobs) for b in build_batches([job("A", A), job("B", B, restaurant="r2")], RULES, travel)] == [1, 1]


def test_5_batching_reduces_the_riders_needed():
    """Three orders, two riders who each take 2: A+B share a rider, C gets the other.
    Without batching (1 order per trip) there are three trips, and the promise
    is too tight for a rider to do two of them in a row: one order is late."""
    jobs = [job("A", A, deadline_min=12), job("B", B, deadline_min=12), job("C", C, deadline_min=12)]
    riders_ = lambda: [RiderState("r1", REST, T0, 2), RiderState("r2", REST, T0, 2)]  # noqa: E731

    batched = build_batches(jobs, RULES, travel)
    plan = assign_riders(batched, riders_(), travel, 3, 6)
    assert len(batched) == 2 and plan.unserved == []

    one_each = rules(
        type(
            "Cfg",
            (),
            dict(
                max_batch_orders=1, batch_radius_km=1.5, max_extra_minutes=8, max_route_minutes=45, handover_minutes=3
            ),
        )()
    )
    single = build_batches(jobs, one_each, travel)
    assert len(single) == 3 and len(assign_riders(single, riders_(), travel, 3, 6).unserved) == 1


def test_a_batch_never_goes_to_a_rider_whose_bag_is_too_small():
    batch = build_batches([job("A", A), job("B", B)], RULES, travel)
    plan = assign_riders(batch, [RiderState("bicycle", REST, T0, 1)], travel, 3, 6)
    assert plan.unserved == [0]


def test_the_rider_who_can_finish_first_gets_the_batch():
    near, far = RiderState("near", REST, T0, 2), RiderState("far", (FAR.lat, FAR.lng), T0, 2)
    plan = assign_riders(build_batches([job("A", A, ready_min=5)], RULES, travel), [far, near], travel, 3, 6)
    assert plan.assigned == {0: "near"}


# ======================= Factor 1: riders =======================


def test_1_no_riders_no_available_slot_and_no_order(db, restaurant, order, dish, customer):
    strict()
    assert slots_for(db, restaurant) and not any(s.available for s in slots_for(db, restaurant))
    with pytest.raises(SlotUnavailable):
        place_order(db, order_payload(restaurant, (dish, 1)), customer)
    assert booked(db, restaurant) == 0  # nothing was reserved
    assert db.execute(select(func.count()).select_from(Order)).scalar_one() == 0


def test_2_one_rider_answer_depends_on_where_they_are(db, restaurant, new_rider):
    """The same single rider, 30 km out of town: ~2 hours away. The earliest slot
    can't be kept; a slot a few hours later can."""
    strict()
    new_rider(at=GeoPoint(lat=31.0098, lng=76.7827))
    options = slots_for(db, restaurant)
    assert not options[0].available and not options[1].available
    assert options[5].available


def test_2b_one_rider_is_evaluated_by_their_actual_workload(db, restaurant, order, new_rider):
    """One rider, one order per trip. The earliest slot fills up with that rider's
    trips (the kitchen has room for 10), while a later slot still has rider time."""
    strict()
    new_rider(max_orders=1)
    placed = 0
    with pytest.raises(SlotUnavailable):
        for _ in range(10):
            order(paid=False)
            placed += 1
    assert 1 <= placed < 10  # each trip there and back is ~9 minutes
    options = slots_for(db, restaurant)
    assert not options[0].available and options[3].available
    assert capacity.has_room(db, db.get(type(restaurant), restaurant.id), [options[0].start], get_config(db))[
        options[0].start
    ]


def _from_before_coordinates(db, o) -> Order:
    """An order placed before orders stored the delivery point (2026-11-18):
    delivery_latitude and delivery_longitude are NULL."""
    db.execute(
        text("UPDATE orders SET delivery_latitude = NULL, delivery_longitude = NULL WHERE id = :id"), {"id": o.id}
    )
    db.commit()
    return db.get(Order, o.id, populate_existing=True)


def test_an_older_order_a_rider_carries_without_a_delivery_point_doesnt_break_slots_or_quotes(
    db, restaurant, order, new_rider, owner, dish, customer
):
    """It used to raise TypeError (float(None)) in supply.point, so every quote and
    slot list for the city answered 500. The leg to that unknown door now takes
    the planner's assumed travel time, as for a rider whose position is unknown."""
    strict()
    rider = new_rider()
    later = slots_for(db, restaurant)[2].start
    old = order(slot=later)  # a booked later slot: the kitchen times it by travel time
    change_status(db, old.id, S.ACCEPTED, owner)
    old = _from_before_coordinates(db, old)
    old.rider_id = rider.id  # claimed the pre-Phase 18 way, outside any batch
    db.commit()

    options = slots_for(db, restaurant)
    assert any(s.available for s in options)
    from app.modules.orders.service import quote

    bill, _ = quote(db, order_payload(restaurant, (dish, 1), location=A), customer)
    assert bill.grand_total > 0


def test_an_older_order_waiting_for_a_rider_without_a_delivery_point_is_left_out_of_planning(
    db, restaurant, order, new_rider, dish, customer
):
    """Like the dispatcher and the batching preview, the slot planner skips an
    order it can't route instead of failing on it."""
    strict()
    new_rider()
    waiting = _from_before_coordinates(db, order())
    assert waiting.rider_id is None and waiting.status is S.PAID

    from app.modules.delivery import supply
    from app.modules.delivery.config import travel
    from app.modules.orders.service import quote

    cfg = get_config(db)
    snap = supply.snapshot(db, datetime.now(UTC), cfg, travel(cfg))
    assert waiting.id not in {j.order_id for j in snap.jobs}
    assert any(s.available for s in slots_for(db, restaurant))
    bill, _ = quote(db, order_payload(restaurant, (dish, 1), location=A), customer)
    assert bill.grand_total > 0


def test_9_rider_capacity_runs_out_while_the_kitchen_still_has_room(db, restaurant, order, new_rider):
    strict(default_kitchen_capacity=50)
    new_rider(max_orders=1)
    later = slots_for(db, restaurant)[2].start
    taken = 0
    with pytest.raises(SlotUnavailable):
        for _ in range(20):
            order(slot=later, paid=False)
            taken += 1
    row = db.execute(select(RestaurantSlotCapacity).where(RestaurantSlotCapacity.slot_start == later)).scalar_one()
    assert row.booked_orders == taken < row.max_orders == 50  # riders, not the kitchen, said no
    assert not next(s for s in slots_for(db, restaurant) if s.start == later).available


def test_11_a_rider_going_offline_is_seen_at_once(db, restaurant, new_rider):
    strict()
    rider = new_rider()
    assert slots_for(db, restaurant)[0].available  # now cached for 30 s...
    riders.set_status(db, rider, RiderStatusIn(online=False))
    assert not any(s.available for s in slots_for(db, restaurant))  # ...but the event cleared it
    riders.set_status(db, rider, RiderStatusIn(online=True, location=AT_RESTAURANT))
    assert slots_for(db, restaurant)[0].available


def test_a_rider_whose_app_went_quiet_counts_as_offline(db, restaurant, new_rider):
    strict()
    rider = new_rider()
    db.execute(
        text("UPDATE rider_profiles SET last_seen_at = now() - interval '21 minutes' WHERE user_id = :id"),
        {"id": rider.id},
    )
    db.commit()
    availability._bump()
    assert not any(s.available for s in slots_for(db, restaurant))
    riders.heartbeat(db, rider, AT_RESTAURANT)
    availability._bump()  # heartbeats don't clear the cache on purpose; the TTL does
    assert slots_for(db, restaurant)[0].available


def test_12_a_rider_finishing_a_delivery_frees_the_slot_again(db, restaurant, ready, new_rider):
    """15-minute slots. The only rider is taking an order 5 km away: they can't be
    back in time for a new ASAP order. Once they deliver it, they can."""
    strict(slot_minutes=15)
    rider = new_rider()
    far = ready(at=FAR)
    backdate_ready(db, far)
    dispatcher.run(db)
    dispatcher.accept(db, offers(db)[0].id, rider)
    assert not slots_for(db, restaurant)[0].available

    change_status(db, far.id, S.OUT_FOR_DELIVERY, rider)
    riders.heartbeat(db, rider, FAR)
    change_status(db, far.id, S.DELIVERED, rider, delivery_code=far.delivery_code)
    assert slots_for(db, restaurant)[0].available
    db.expire_all()
    assignment = db.execute(select(RiderAssignment)).scalar_one()
    assert assignment.status is AssignmentStatus.COMPLETED
    assert db.get(DeliveryBatch, assignment.batch_id).status is BatchStatus.COMPLETED


# ======================= Factor 3: batching before assignment =======================


def test_3_two_nearby_ready_orders_become_one_batch_before_any_rider_has_them(db, ready, new_rider):
    strict()
    new_rider(), new_rider()
    a = ready(at=A)
    assert live_batches(db) == {}  # alone: it waits up to 75 s for a partner
    b = ready(at=B)  # a partner: the batch is full, finalized at once
    assert list(live_batches(db).values()) == [{a.id, b.id}]
    [offer] = offers(db)  # ONE rider is offered the pair
    assert db.get(Order, a.id).rider_id is None and db.get(Order, b.id).rider_id is None


def test_4_an_incompatible_third_order_gets_its_own_batch_and_rider(db, ready, new_rider):
    strict()
    r1, r2 = new_rider(), new_rider()
    a, b, c = ready(at=A), ready(at=B), ready(at=C)
    backdate_ready(db, c)  # c has waited past the window with no partner
    dispatcher.run(db)
    assert sorted(len(m) for m in live_batches(db).values()) == [1, 2]
    assert {c.id} in live_batches(db).values()
    assert {o.rider_id for o in offers(db)} == {r1.id, r2.id}  # two batches, two riders
    for o in offers(db):
        dispatcher.accept(db, o.id, db.get(type(r1), o.rider_id))
    db.expire_all()
    assert db.get(Order, a.id).rider_id == db.get(Order, b.id).rider_id != db.get(Order, c.id).rider_id


def test_an_order_waits_for_a_partner_but_never_longer_than_the_window(db, ready, new_rider):
    strict()
    new_rider()
    a = ready(at=A)
    dispatcher.run(db)
    assert live_batches(db) == {}
    backdate_ready(db, a, seconds=76)
    dispatcher.run(db)
    assert list(live_batches(db).values()) == [{a.id}] and len(offers(db)) == 1


def test_a_batch_goes_to_a_rider_whose_bag_fits_it(db, ready, new_rider):
    strict()
    small, big = new_rider(max_orders=1), new_rider(max_orders=2, at=GeoPoint(lat=30.7300, lng=76.7700))
    a, b = ready(at=A), ready(at=B)
    [offer] = offers(db)  # the pair, to the rider who's further away but can carry two
    assert offer.rider_id == big.id != small.id
    dispatcher.accept(db, offer.id, big)
    assert {db.get(Order, a.id).rider_id, db.get(Order, b.id).rider_id} == {big.id}


def test_with_only_one_order_bags_nothing_is_paired(db, ready, new_rider):
    strict()
    new_rider(max_orders=1), new_rider(max_orders=1)
    ready(at=A), ready(at=B)
    assert sorted(len(m) for m in live_batches(db).values()) == [1, 1] and len(offers(db)) == 2


# ======================= Factor 2: the kitchen =======================


def test_7_and_8_the_kitchen_fills_up_while_riders_are_free(db, restaurant, order, new_rider):
    strict(default_kitchen_capacity=2)
    for _ in range(4):
        new_rider()
    first = slots_for(db, restaurant)[0]
    order(paid=False), order(paid=False)
    with pytest.raises(SlotUnavailable):
        order(paid=False)
    options = slots_for(db, restaurant)
    assert not options[0].available and options[1].available  # this slot only
    # The riders could still do it: it was the kitchen that said no.
    cfg = get_config(db)
    snap_check = availability.RiderCheck(
        availability.snapshot(db, menu_repo.db_now(db), cfg, availability.make_travel(cfg)),
        cfg,
        availability.make_travel(cfg),
    )
    job_ = availability.new_job(
        restaurant,
        A.lat,
        A.lng,
        availability.Slot(first.start, first.end),
        True,
        menu_repo.db_now(db),
        availability.make_travel(cfg),
    )
    assert snap_check.ok(job_)


def test_each_restaurant_and_slot_has_its_own_limit(db, restaurant, order, new_rider, admin, client):
    strict()
    new_rider()
    h = _login(client, admin.email)
    assert (
        client.put(
            f"/api/v1/admin/restaurants/{restaurant.id}/kitchen-capacity", json={"per_slot": 1}, headers=h
        ).status_code
        == 200
    )
    db.expire_all()
    later = slots_for(db, restaurant)[2]
    r = client.put(
        f"/api/v1/admin/restaurants/{restaurant.id}/slots/{later.start.isoformat()}", json={"max_orders": 3}, headers=h
    )
    assert r.status_code == 200 and r.json()["max_orders"] == 3 and r.json()["is_override"]
    order(paid=False)
    with pytest.raises(SlotUnavailable):
        order(paid=False)  # ASAP slot: the restaurant's limit of 1
    for _ in range(3):
        order(slot=later.start, paid=False)  # this slot: 3
    with pytest.raises(SlotUnavailable):
        order(slot=later.start, paid=False)
    closed = client.put(
        f"/api/v1/admin/restaurants/{restaurant.id}/slots/{slots_for(db, restaurant)[1].start.isoformat()}",
        json={"is_closed": True},
        headers=h,
    )
    assert closed.json()["is_closed"] is True and not slots_for(db, restaurant)[1].available


def test_13_cancelling_before_cooking_gives_the_place_back_once(
    db, restaurant, order, new_rider, customer, admin, owner
):
    strict(default_kitchen_capacity=1)
    new_rider()
    mine = order(who=customer)
    assert booked(db, restaurant) == 1 and not slots_for(db, restaurant)[0].available
    cancel(db, mine.id, customer, "Changed my mind")
    assert booked(db, restaurant) == 0 and db.get(Order, mine.id).capacity_released_at is not None
    assert capacity.release(db, db.get(Order, mine.id)) is False  # a second release gives nothing back
    db.commit()
    assert booked(db, restaurant) == 0
    assert slots_for(db, restaurant)[0].available

    cooking = order()
    for s in (S.ACCEPTED, S.PREPARING):
        change_status(db, cooking.id, s, owner)
    cancel(db, cooking.id, admin, "Kitchen fire")
    assert booked(db, restaurant) == 1  # cooking had started: the kitchen's time was spent


def test_14_a_failed_payment_releases_the_reservation(db, restaurant, order, new_rider, customer):
    strict(default_kitchen_capacity=1)
    new_rider()
    unpaid = order(who=customer, paid=False)
    pay(db, unpaid.id, "declined-1", SimulatedOutcome.failure, customer)  # declined: may retry until pay_by
    assert booked(db, restaurant) == 1
    db.execute(text("UPDATE orders SET pay_by = now() - interval '1 second' WHERE id = :id"), {"id": unpaid.id})
    db.commit()
    assert run_timeouts(db).payment_expired == 1
    assert booked(db, restaurant) == 0
    assert db.get(Order, unpaid.id, populate_existing=True).status is S.PAYMENT_FAILED


def test_a_rejected_order_releases_its_place(db, restaurant, order, new_rider, owner):
    strict(default_kitchen_capacity=1)
    new_rider()
    o = order()
    change_status(db, o.id, S.REJECTED, owner, "Out of gas")
    assert booked(db, restaurant) == 0


def test_15_ten_customers_racing_for_three_places(db, restaurant, dish, make_user, new_rider):
    strict(default_kitchen_capacity=3)
    for _ in range(5):
        new_rider()
    customers = [make_user() for _ in range(10)]

    def try_order(i):
        session = SessionLocal()
        try:
            place_order(session, order_payload(restaurant, (dish, 1)), customers[i])
            return "ok"
        except SlotUnavailable:
            return "full"
        finally:
            session.close()

    results = _run_concurrently(10, try_order)
    assert results.count("ok") == 3 and results.count("full") == 7
    assert booked(db, restaurant) == 3
    assert db.execute(select(func.count()).select_from(Order)).scalar_one() == 3


def test_the_database_itself_refuses_overbooking(db, restaurant):
    slot = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
    db.add(RestaurantSlotCapacity(restaurant_id=restaurant.id, slot_start=slot, max_orders=1, booked_orders=1))
    db.commit()
    with pytest.raises(IntegrityError, match="never_overbooked"):
        db.execute(text("UPDATE restaurant_slot_capacity SET booked_orders = 2"))
    db.rollback()


# ======================= The availability engine, end to end =======================


def test_10_riders_and_kitchen_both_free_the_order_is_accepted(db, restaurant, order, new_rider):
    strict()
    new_rider()
    options = slots_for(db, restaurant)
    assert options[0].available and options[0].asap
    asap = order()
    assert asap.is_asap and (asap.slot_start, asap.slot_end) == (options[0].start, options[0].end)
    later = order(slot=options[4].start)
    assert not later.is_asap and later.slot_start == options[4].start
    assert booked(db, restaurant) == 2


def test_slots_are_fixed_windows_in_india_time(db, restaurant, new_rider):
    strict()
    new_rider()
    options = slots_for(db, restaurant)
    assert len(options) >= 11  # 6 hours of 30-minute slots
    for o in options:
        local = o.start.astimezone(availability.business_tz())
        assert local.minute in (0, 30) and o.end - o.start == timedelta(minutes=30)
    assert [o.asap for o in options].count(True) == 1


def test_a_slot_that_isnt_one_is_refused(db, restaurant, order, new_rider):
    strict()
    new_rider()
    odd = slots_for(db, restaurant)[2].start + timedelta(minutes=7)
    from app.core.exceptions import Unprocessable

    with pytest.raises(Unprocessable):
        order(slot=odd)
    with pytest.raises(SlotUnavailable):  # it was bookable once; time has moved on
        order(slot=slots_for(db, restaurant)[0].start - timedelta(hours=1))


def test_service_hours_bound_the_slots(db, restaurant, new_rider):
    strict(service_start_minute=600, service_end_minute=630)  # one slot a day: 10:00-10:30 IST
    new_rider()
    for o in slots_for(db, restaurant):  # none at all unless 10:00 is within the next 6 hours
        assert o.start.astimezone(availability.business_tz()).strftime("%H:%M") == "10:00"


# ======================= Dispatch: offers, accepting, concurrency =======================


def test_an_offer_shows_the_pickup_but_not_the_customer(db, ready, new_rider, customer):
    strict(batching_window_seconds=0)
    rider = new_rider()
    o = ready(who=customer)
    offer = riders.my_day(db, rider).offer
    assert offer.order_count == 1 and offer.restaurant_name == "Sharma Dhaba"
    assert "delivery_address" not in offer.model_dump()
    assert offer.rider_pay == (D("20") + D("6") * o.distance_km).quantize(D("1"))
    with pytest.raises(NotFound):
        get_order(db, o.id, rider)  # not theirs yet
    dispatcher.accept(db, offer.assignment_id, rider)
    assert get_order(db, o.id, rider).id == o.id
    event = db.execute(select(OutboxEvent).where(OutboxEvent.event_type == "order.rider_assigned")).scalar_one()
    [message] = messages_for(event.event_type, event.payload)
    assert message.user_id == str(customer.id) and message.title == f"{rider.name.split()[0]} will deliver your order"


def test_a_rejected_offer_goes_to_the_next_rider(db, ready, new_rider):
    strict(batching_window_seconds=0)
    first = new_rider(at=AT_RESTAURANT)
    second = new_rider(at=GeoPoint(lat=30.7300, lng=76.7700))  # further away: second choice
    ready()
    [offer] = offers(db)
    assert offer.rider_id == first.id
    dispatcher.reject(db, offer.id, first, "Tyre puncture")
    [offer] = offers(db)
    assert offer.rider_id == second.id
    dispatcher.reject(db, offer.id, second)
    assert offers(db) == []  # both said no: it waits for someone new


def test_an_unanswered_offer_expires_and_moves_on(db, ready, new_rider):
    strict(batching_window_seconds=0)
    first, second = new_rider(), new_rider(at=GeoPoint(lat=30.7300, lng=76.7700))
    ready()
    [offer] = offers(db)
    db.execute(text("UPDATE rider_assignments SET expires_at = now() - interval '1 second'"))
    db.commit()
    with pytest.raises(Conflict, match="expired"):
        dispatcher.accept(db, offer.id, first)
    report = dispatcher.run(db)
    assert report.offers_expired == 1 and report.offers_made == 1
    assert offers(db)[0].rider_id == second.id


def test_a_rider_cant_answer_someone_elses_offer(db, ready, new_rider):
    strict(batching_window_seconds=0)
    rider, other = new_rider(), new_rider(online=False)
    ready()
    [offer] = offers(db)
    with pytest.raises(NotFound):
        dispatcher.accept(db, offer.id, other)
    assert offer.rider_id == rider.id


def test_a_rider_has_one_batch_at_a_time(db, ready, new_rider):
    strict(batching_window_seconds=0)
    rider = new_rider()
    first = ready(at=A)
    give_to(db, first.id, rider)
    second = ready(at=C)
    assert offers(db) == []  # the only rider is busy
    change_status(db, first.id, S.OUT_FOR_DELIVERY, rider)
    change_status(db, first.id, S.DELIVERED, rider, delivery_code=first.delivery_code)
    [offer] = offers(db)  # delivering frees the rider, and the waiting batch is offered at once
    assert offer.rider_id == rider.id
    dispatcher.accept(db, offer.id, rider)
    assert db.get(Order, second.id, populate_existing=True).rider_id == rider.id


def test_giving_back_before_pickup_reoffers_it_elsewhere(db, ready, new_rider):
    strict(batching_window_seconds=0)
    rider, other = new_rider(), new_rider(at=GeoPoint(lat=30.7300, lng=76.7700))
    o = ready()
    give_to(db, o.id, rider)
    dispatcher.give_back(db, rider)
    db.expire_all()
    assert db.get(Order, o.id).rider_id is None
    assert [a.rider_id for a in offers(db)] == [other.id]
    dispatcher.accept(db, offers(db)[0].id, other)
    change_status(db, o.id, S.OUT_FOR_DELIVERY, other)
    with pytest.raises(InvalidTransition):
        dispatcher.give_back(db, other)  # the food is on the bike


def test_going_offline_with_a_delivery_is_refused_and_an_open_offer_lapses(db, ready, new_rider):
    strict(batching_window_seconds=0)
    rider = new_rider()
    o = ready()
    [offer] = offers(db)
    riders.set_status(db, rider, RiderStatusIn(online=False))  # an offer only: it lapses
    db.expire_all()
    assert db.get(RiderAssignment, offer.id).status is AssignmentStatus.EXPIRED
    give_to(db, o.id, rider)  # back online: offered again
    with pytest.raises(Conflict, match="before going offline"):
        riders.set_status(db, rider, RiderStatusIn(online=False))


def test_16_concurrent_dispatchers_never_duplicate_batches_or_assignments(db, restaurant, order, new_rider):
    strict()
    for _ in range(4):
        new_rider()
    # Four READY orders (two compatible pairs), made READY behind the dispatcher's
    # back so no pass has run yet. Then 8 dispatchers start at the same moment.
    placed = [order(at=A), order(at=B), order(at=A), order(at=B)]
    db.execute(text("UPDATE orders SET status = 'READY' WHERE id = ANY(:ids)"), {"ids": [o.id for o in placed]})
    db.commit()

    def one_pass(_):
        session = SessionLocal()
        try:
            return dispatcher.run(session, no_wait=True).ran
        finally:
            session.close()

    ran = _run_concurrently(8, one_pass)
    assert ran.count(True) >= 1
    batches = live_batches(db)
    members = [oid for m in batches.values() for oid in m]
    assert sorted(members) == sorted(o.id for o in placed)  # every order in exactly one live batch
    assert sorted(len(m) for m in batches.values()) == [2, 2]
    live = (
        db.execute(select(RiderAssignment).where(RiderAssignment.status.in_(["OFFERED", "ACCEPTED"]))).scalars().all()
    )
    assert len({a.batch_id for a in live}) == len(live) == 2  # one rider per batch
    assert len({a.rider_id for a in live}) == 2  # one batch per rider


def test_the_database_backs_up_the_one_batch_one_rider_rules(db, ready, new_rider):
    strict(batching_window_seconds=0)
    new_rider()
    other = new_rider()
    o = ready()
    [offer] = offers(db)
    with pytest.raises(IntegrityError, match="uq_delivery_batch_orders_one_live_batch"):
        batch = DeliveryBatch(restaurant_id=o.restaurant_id, route_minutes=D("3"), deliver_by=o.slot_end)
        db.add(batch)
        db.flush()
        db.add(DeliveryBatchOrder(batch_id=batch.id, order_id=o.id, sequence=1, eta_at=o.slot_end))
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError, match="uq_rider_assignments_one_live_per_batch"):
        db.add(RiderAssignment(rider_id=other.id, batch_id=offer.batch_id, expires_at=o.slot_end))
        db.flush()
    db.rollback()


def test_one_rider_tapping_accept_on_two_phones_accepts_once(db, ready, new_rider):
    strict(batching_window_seconds=0)
    rider = new_rider()
    o = ready()
    [offer] = offers(db)

    def tap(_):
        session = SessionLocal()
        try:
            dispatcher.accept(session, offer.id, rider)
            return "accepted"
        except Conflict:
            return "already"
        finally:
            session.close()

    assert sorted(_run_concurrently(5, tap)) == ["accepted"] + ["already"] * 4
    assigned = db.execute(select(OutboxEvent).where(OutboxEvent.event_type == "order.rider_assigned")).scalars().all()
    assert len(assigned) == 1 and db.get(Order, o.id, populate_existing=True).rider_id == rider.id


# ======================= What customers can and can't see =======================


def _login(client, email):
    token = client.post("/api/v1/auth/login", data={"username": email, "password": TEST_PASSWORD}).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


def test_17_customers_see_available_or_not_and_nothing_else(db, client, restaurant, dish, customer, new_rider, admin):
    strict(default_kitchen_capacity=1)
    h = _login(client, customer.email)
    url = f"/api/v1/restaurants/{restaurant.id}/delivery-slots?lat={A.lat}&lng={A.lng}"
    body = client.get(url, headers=h).json()
    assert body and all(set(s) == {"start", "end", "label", "available", "asap"} for s in body)
    assert not any(s["available"] for s in body)  # no riders at all...

    order_body = order_payload(restaurant, (dish, 1)).model_dump(mode="json")
    no_rider = client.post("/api/v1/orders", json=order_body, headers=h)
    new_rider()
    assert client.post("/api/v1/orders", json=order_body, headers=h).status_code == 201
    kitchen_full = client.post("/api/v1/orders", json=order_body, headers=h)
    # ...two different reasons, one identical answer.
    assert no_rider.status_code == kitchen_full.status_code == 409
    assert no_rider.json() == kitchen_full.json()
    assert no_rider.json()["detail"] == SLOT_UNAVAILABLE_MESSAGE and no_rider.json()["slot_unavailable"] is True

    # The internal numbers exist, but only for admins.
    for path in ("/api/v1/admin/dispatch-config", f"/api/v1/admin/restaurants/{restaurant.id}/slots"):
        assert client.get(path, headers=h).status_code == 403
    assert (
        client.get(f"/api/v1/admin/restaurants/{restaurant.id}/slots", headers=_login(client, admin.email)).json()[0][
            "booked_orders"
        ]
        >= 0
    )
    order_out = client.get("/api/v1/orders", headers=h).json()[0]
    full = client.get(f"/api/v1/orders/{order_out['id']}", headers=h).json()
    leaked = {"max_orders", "booked_orders", "riders", "batch", "batch_id", "capacity", "capacity_released_at"}
    assert leaked.isdisjoint(full) and leaked.isdisjoint(body[0])


def test_admins_tune_the_dials_and_customers_cant(client, customer, admin, restaurant, rider):
    h = _login(client, admin.email)
    changed = client.patch(
        "/api/v1/admin/dispatch-config", json={"max_batch_orders": 3, "batching_window_seconds": 60}, headers=h
    )
    assert changed.status_code == 200 and changed.json()["max_batch_orders"] == 3
    assert client.patch("/api/v1/admin/dispatch-config", json={"slot_minutes": 25}, headers=h).status_code == 422
    assert client.patch("/api/v1/admin/dispatch-config", json={"max_batch_orders": 9}, headers=h).status_code == 422
    cap = client.put(f"/api/v1/admin/restaurants/{restaurant.id}/kitchen-capacity", json={"per_slot": 6}, headers=h)
    assert cap.status_code == 200 and all(s["max_orders"] == 6 for s in cap.json())
    bike = client.patch(f"/api/v1/admin/riders/{rider.id}", json={"vehicle": "BICYCLE", "max_orders": 1}, headers=h)
    assert bike.json()["vehicle"] == "BICYCLE" and bike.json()["max_orders"] == 1
    assert (
        client.patch(
            "/api/v1/admin/dispatch-config", json={"max_batch_orders": 2}, headers=_login(client, customer.email)
        ).status_code
        == 403
    )


# ======================= 18: the rest of the app still works =======================


def test_18_the_whole_journey_with_every_check_switched_on(db, client, restaurant, dish, customer, owner, make_user):
    """Address -> slots -> quote -> order in a chosen slot -> pay -> kitchen ->
    batch -> offer -> accept -> pick up -> deliver with the code. Riders,
    kitchen limits and batching all on (the earlier test files run with them off)."""
    strict(batching_window_seconds=0)
    rider = make_user(Role.RIDER)
    cust_h, owner_h, rider_h = _login(client, customer.email), _login(client, owner.email), _login(client, rider.email)
    online = {"online": True, "location": {"lat": AT_RESTAURANT.lat, "lng": AT_RESTAURANT.lng}}
    assert client.put("/api/v1/rider/status", json=online, headers=rider_h).status_code == 200

    slots = client.get(
        f"/api/v1/restaurants/{restaurant.id}/delivery-slots?lat={A.lat}&lng={A.lng}", headers=cust_h
    ).json()
    chosen = next(s for s in slots[1:] if s["available"])
    body = {**order_payload(restaurant, (dish, 2)).model_dump(mode="json"), "delivery_slot_start": chosen["start"]}
    quote = client.post("/api/v1/orders/quote", json=body, headers=cust_h).json()
    assert quote["slot_available"] is True
    placed = client.post("/api/v1/orders", json={**body, "expected_total": quote["grand_total"]}, headers=cust_h)
    assert placed.status_code == 201, placed.text
    o = placed.json()
    assert datetime.fromisoformat(o["slot_start"]) == datetime.fromisoformat(chosen["start"]) and o["is_asap"] is False
    pay_h = {**cust_h, "Idempotency-Key": f"pay-{o['id']}"}
    assert client.post(f"/api/v1/orders/{o['id']}/payments", headers=pay_h).status_code == 201

    status_url = f"/api/v1/orders/{o['id']}/status"
    for s in ("ACCEPTED", "PREPARING", "READY"):
        assert client.patch(status_url, json={"status": s}, headers=owner_h).status_code == 200
    board = client.get(f"/api/v1/restaurants/{restaurant.id}/orders?view=recent", headers=owner_h).json()
    active_board = client.get(f"/api/v1/restaurants/{restaurant.id}/orders", headers=owner_h).json()
    assert any(k["slot_start"] for k in active_board + board)

    offer = client.get("/api/v1/rider/me", headers=rider_h).json()["offer"]
    assert client.post(f"/api/v1/rider/offers/{offer['assignment_id']}/accept", headers=rider_h).status_code == 200
    code = client.get(f"/api/v1/orders/{o['id']}", headers=cust_h).json()["delivery_code"]
    assert client.patch(status_url, json={"status": "OUT_FOR_DELIVERY"}, headers=rider_h).status_code == 200
    done = client.patch(status_url, json={"status": "DELIVERED", "delivery_code": code}, headers=rider_h)
    assert done.status_code == 200 and done.json()["status"] == "DELIVERED"
    me = client.get("/api/v1/rider/me", headers=rider_h).json()
    assert me["active"] == [] and me["deliveries_today"] == 1 and me["offer"] is None


def test_the_quote_says_when_the_slot_has_gone(db, client, restaurant, dish, customer):
    strict()  # no riders online
    h = _login(client, customer.email)
    body = order_payload(restaurant, (dish, 1)).model_dump(mode="json")
    q = client.post("/api/v1/orders/quote", json=body, headers=h)
    assert q.status_code == 200 and q.json()["slot_available"] is False and q.json()["grand_total"]


def test_a_too_far_address_gets_the_usual_answer_not_slots(db, client, restaurant, customer):
    h = _login(client, customer.email)
    r = client.get(f"/api/v1/restaurants/{restaurant.id}/delivery-slots?lat=28.61&lng=77.20", headers=h)
    assert r.status_code == 422  # Delhi: outside the delivery area, as at checkout
