"""The rider's "orders near you" board and taking a batch from it (delivery/nearby.py).

Places (see test_delivery.py): the restaurant is in Sector 17; AT_RESTAURANT is
next to it; A is ~1 km away; FAR is 5 km away in a straight line, 6.25 km by
road, so it's outside the default 5 km pickup radius.
"""

import pytest
from sqlalchemy import event, select

from app.core.exceptions import Conflict
from app.database.session import SessionLocal, engine, transaction
from app.modules.delivery import dispatcher, nearby, riders
from app.modules.delivery.fleet_ids import FLEET_DOMAIN
from app.modules.delivery.model import AssignmentStatus, BatchStatus, DeliveryBatch, RiderAssignment
from app.modules.delivery.rider_accounts import start_active
from app.modules.delivery.schema import RiderStatusIn
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.schema import GeoPoint
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.users.model import Role, User
from tests.conftest import TEST_PASSWORD, TEST_PASSWORD_HASH, set_dispatch
from tests.helpers import AT_RESTAURANT, go_online, order_payload
from tests.test_delivery import _run_concurrently

A = GeoPoint(lat=30.7333, lng=76.7794)
FAR = GeoPoint(lat=30.7848, lng=76.7827)


@pytest.fixture
def dish(make_item):
    return make_item("Dal Makhani", "240.00", stock=None, track_stock=False)


@pytest.fixture
def ready(db, restaurant, dish, owner, make_user):
    """A paid order the kitchen has marked READY (not yet batched)."""

    def _ready(at: GeoPoint = A):
        who = make_user()
        o = place_order(db, order_payload(restaurant, (dish, 1), location=at), who)
        pay(db, o.id, f"key-{o.id}", SimulatedOutcome.success, who)
        for status in (S.ACCEPTED, S.PREPARING, S.READY):
            change_status(db, o.id, status, owner)
        return db.get(Order, o.id, populate_existing=True)

    return _ready


@pytest.fixture
def batched(db, ready):
    """READY orders, batched by the dispatcher while no rider is online: a
    PENDING batch that nobody has been offered."""

    def _batched(*where: GeoPoint):
        # A long batching window, so orders made one after another can share a
        # batch (each READY kicks a pass), then "dispatch now" finalizes them.
        set_dispatch(batching_window_seconds=600)
        orders = [ready(at) for at in (where or (A,))]
        dispatcher.run(db, no_wait=True)
        db.expire_all()
        return orders

    return _batched


def fleet_rider(db, n=1) -> User:
    user = User(name=f"Fleet {n}", email=f"x-{n}@{FLEET_DOMAIN}", password_hash=TEST_PASSWORD_HASH, role=Role.RIDER)
    db.add(user)
    db.commit()
    with transaction(db):
        start_active(db, user, "Test fleet rider")
    return user


def the_batch(db) -> DeliveryBatch:
    db.expire_all()
    return db.execute(select(DeliveryBatch)).scalar_one()


def live(db, rider):
    db.expire_all()
    return db.execute(
        select(RiderAssignment).where(
            RiderAssignment.rider_id == rider.id,
            RiderAssignment.status.in_((AssignmentStatus.OFFERED, AssignmentStatus.ACCEPTED)),
        )
    ).scalar_one_or_none()


# ---------- choosing a location comes first ----------


def test_a_rider_must_say_where_they_are_before_going_online(db, rider):
    with pytest.raises(Conflict, match="Choose where you are"):
        riders.set_status(db, rider, RiderStatusIn(online=True))
    board = nearby.board(db, rider)
    assert board.location is None and board.restaurants == []

    go_online(db, rider, AT_RESTAURANT)
    riders.set_status(db, rider, RiderStatusIn(online=False))
    # The location is kept: next time "Go online" alone is enough.
    assert riders.set_status(db, rider, RiderStatusIn(online=True)).is_online
    assert riders.my_day(db, rider).location == AT_RESTAURANT


# ---------- what the board shows ----------


def test_the_board_shows_trips_and_packed_orders_grouped_by_restaurant(db, client, ready, rider):
    set_dispatch(batching_window_seconds=75)
    go_online(db, rider, AT_RESTAURANT)
    first = ready(A)
    dispatcher.run(db)  # the order is waiting the batching window for a partner
    # Not a trip yet, but shown at once as packed and waiting: no minute-and-a-half of an empty board.
    [group] = nearby.board(db, rider).restaurants
    assert group.batches == [] and group.waiting.order_count == 1 and group.waiting.item_count == 1

    dispatcher.run(db, no_wait=True)  # now it's a finished batch (and offered to this rider)
    board = nearby.board(db, rider)
    [group] = board.restaurants
    assert group.name == "Sharma Dhaba" and float(group.distance_km) < 0.2
    assert group.waiting is None  # it's in the trip now
    [trip] = group.batches
    assert trip.order_count == 1 and trip.item_count == 1 and trip.fits_your_bag and trip.offered_to_you
    assert trip.total_distance_km == first.distance_km and trip.rider_pay > 0

    token = client.post("/api/v1/auth/login", data={"username": rider.email, "password": TEST_PASSWORD}).json()
    body = client.get("/api/v1/rider/nearby", headers={"Authorization": f"Bearer {token['access_token']}"}).json()
    assert body["restaurants"][0]["batches"][0]["batch_id"] == str(trip.batch_id)
    assert "delivery_address" not in str(body) and "House 12" not in str(body)  # no customer addresses yet


def test_only_restaurants_within_the_pickup_radius_are_shown(db, batched, rider):
    batched()
    go_online(db, rider, FAR)  # 6.25 km by road
    board = nearby.board(db, rider)
    assert board.location == FAR and board.restaurants == []
    # ...but the empty board says why: one packed trip, a little over 6 km away.
    assert board.outside_range == 1 and 6 < float(board.nearest_outside_km) < 6.5
    with pytest.raises(Conflict, match="outside your 5.00 km range"):
        nearby.take(db, the_batch(db).id, rider)

    riders.heartbeat(db, rider, A)  # the rider moves (or picks a closer spot)
    assert len(nearby.board(db, rider).restaurants) == 1

    set_dispatch(rider_pickup_radius_km=10)  # or ops widen the radius
    riders.heartbeat(db, rider, FAR)
    assert len(nearby.board(db, rider).restaurants) == 1


def test_an_offline_rider_sees_nothing(db, batched, rider):
    batched()
    go_online(db, rider, AT_RESTAURANT)
    riders.set_status(db, rider, RiderStatusIn(online=False))
    board = nearby.board(db, rider)
    assert board.online is False and board.restaurants == []
    with pytest.raises(Conflict, match="Go online"):
        nearby.take(db, the_batch(db).id, rider)


# ---------- taking a batch ----------


def test_taking_a_batch_gives_the_rider_every_order_in_it(db, batched, rider):
    orders = batched(A, A)  # two orders close together: one batch of two
    batch = the_batch(db)
    go_online(db, rider, AT_RESTAURANT)  # the dispatcher offers it to them too...
    riders.set_status(db, rider, RiderStatusIn(online=True, location=A))
    nearby.take(db, batch.id, rider)  # ...but they take it from the board

    db.expire_all()
    assert db.get(DeliveryBatch, batch.id).status is BatchStatus.ASSIGNED
    assert {db.get(Order, o.id).rider_id for o in orders} == {rider.id}
    assert live(db, rider).status is AssignmentStatus.ACCEPTED  # the offer was the one accepted
    day = riders.my_day(db, rider)
    assert day.offer is None and [s.sequence for s in day.active] == [1, 2]
    assert nearby.board(db, rider).restaurants == []  # taken: off everyone's board


def test_taking_a_batch_offered_to_someone_else_withdraws_their_offer(db, batched, make_user):
    batched()
    pushed, nearby_rider = make_user(Role.RIDER), make_user(Role.RIDER)
    go_online(db, pushed, AT_RESTAURANT)  # gets the push offer
    offer = live(db, pushed)
    assert offer.status is AssignmentStatus.OFFERED
    go_online(db, nearby_rider, A)
    [group] = nearby.board(db, nearby_rider).restaurants
    assert group.batches[0].offered_to_you is False  # visible, and still takeable

    nearby.take(db, the_batch(db).id, nearby_rider)
    db.expire_all()
    assert db.get(RiderAssignment, offer.id).reason == dispatcher.TAKEN
    with pytest.raises(Conflict, match="Another rider nearby took this delivery first"):
        dispatcher.accept(db, offer.id, pushed)


def test_a_rider_who_already_has_a_trip_or_a_small_bag_cannot_take_one(db, batched, ready, make_user):
    batched(A, A)
    small = make_user(Role.RIDER)
    riders.profile_for(db, small).max_orders = 1
    db.commit()
    go_online(db, small, A)
    [group] = nearby.board(db, small).restaurants
    assert group.batches[0].fits_your_bag is False
    with pytest.raises(Conflict, match="This trip has 2 orders; your bag takes 1"):
        nearby.take(db, group.batches[0].batch_id, small)

    busy = make_user(Role.RIDER)
    go_online(db, busy, A)
    nearby.take(db, group.batches[0].batch_id, busy)
    ready(A)
    dispatcher.run(db, no_wait=True)
    second = db.execute(select(DeliveryBatch).where(DeliveryBatch.status == BatchStatus.PENDING)).scalar_one()
    with pytest.raises(Conflict, match="Finish your current delivery first"):
        nearby.take(db, second.id, busy)


def test_two_riders_tapping_take_at_once_one_wins(db, batched, make_user):
    batched()
    batch_id = the_batch(db).id
    people = [make_user(Role.RIDER) for _ in range(5)]
    for p in people:
        go_online(db, p, A)

    def tap(i):
        session = SessionLocal()
        try:
            nearby.take(session, batch_id, session.get(User, people[i].id))
            return "took it"
        except Conflict:
            return "too late"
        finally:
            session.close()

    assert sorted(_run_concurrently(5, tap)) == ["too late"] * 4 + ["took it"]
    db.expire_all()
    accepted = db.execute(
        select(RiderAssignment).where(
            RiderAssignment.batch_id == batch_id, RiderAssignment.status == AssignmentStatus.ACCEPTED
        )
    ).all()
    assert len(accepted) == 1


# ---------- push offers: people in range before the demo fleet ----------


def test_a_person_in_range_is_offered_the_batch_before_a_nearer_fleet_rider(db, ready, make_user):
    robot = fleet_rider(db)
    go_online(db, robot, AT_RESTAURANT)  # right at the restaurant
    person = make_user(Role.RIDER)
    go_online(db, person, A)  # ~1 km away, inside the radius
    ready(A)
    dispatcher.run(db, no_wait=True)
    assert live(db, person).status is AssignmentStatus.OFFERED
    assert live(db, robot) is None

    # A person outside the radius doesn't jump the queue: nearest wins as before.
    riders.set_status(db, person, RiderStatusIn(online=False))
    far = make_user(Role.RIDER)
    go_online(db, far, FAR)
    dispatcher.run(db, no_wait=True)
    assert live(db, robot) is not None and live(db, far) is None


# ---------- /rider/me no longer does two queries per delivery ----------


def test_my_day_runs_the_same_number_of_queries_however_many_deliveries(db, ready, rider):
    go_online(db, rider, AT_RESTAURANT)

    def deliver_one():
        o = ready(A)
        dispatcher.run(db, no_wait=True)
        dispatcher.accept(db, riders.my_day(db, rider).offer.assignment_id, rider)
        change_status(db, o.id, S.OUT_FOR_DELIVERY, rider)
        code = db.get(Order, o.id, populate_existing=True).delivery_code
        change_status(db, o.id, S.DELIVERED, rider, delivery_code=code)

    def queries() -> int:
        count = {"n": 0}

        def on_query(*_):
            count["n"] += 1

        event.listen(engine, "before_cursor_execute", on_query)
        try:
            session = SessionLocal()
            riders.my_day(session, session.get(User, rider.id))
            session.close()
        finally:
            event.remove(engine, "before_cursor_execute", on_query)
        return count["n"]

    deliver_one()
    one = queries()
    for _ in range(3):
        deliver_one()
    assert riders.my_day(db, rider).deliveries_today == 4
    assert queries() == one


# ---------- packed orders not grouped yet: "Take now" ----------


def test_take_now_batches_a_restaurants_packed_orders_then_hands_over_the_trip(db, ready, rider):
    set_dispatch(batching_window_seconds=600, max_batch_orders=3)  # trips of up to 3; up to 10 min to fill
    riders.profile_for(db, rider).max_orders = 3  # so two orders don't fill a trip (a full one goes at once)
    db.commit()
    go_online(db, rider, AT_RESTAURANT)
    orders = [ready(A), ready(A)]
    dispatcher.run(db)
    [group] = nearby.board(db, rider).restaurants
    assert group.batches == [] and group.waiting.order_count == 2

    nearby.take_ready(db, group.restaurant_id, rider)
    db.expire_all()
    # Batched first (one trip of two, by the same rules as any trip), then given to the rider.
    batch = the_batch(db)
    assert batch.status is BatchStatus.ASSIGNED
    assert {db.get(Order, o.id).rider_id for o in orders} == {rider.id}
    assert [s.sequence for s in riders.my_day(db, rider).active] == [1, 2]
    assert nearby.board(db, rider).restaurants == []


def test_take_now_sizes_the_trip_to_the_riders_bag(db, ready, make_user):
    set_dispatch(batching_window_seconds=600, max_batch_orders=4)
    big = make_user(Role.RIDER)
    riders.profile_for(db, big).max_orders = 4  # a big bag online: three orders can wait for a fourth
    db.commit()
    go_online(db, big, FAR)  # out of range of this restaurant, so it takes nothing itself
    ready(A), ready(A), ready(A)
    small = make_user(Role.RIDER)
    riders.profile_for(db, small).max_orders = 1
    db.commit()
    go_online(db, small, A)
    [group] = nearby.board(db, small).restaurants
    assert group.waiting.order_count == 3
    nearby.take_ready(db, group.restaurant_id, small)
    assert len(riders.my_day(db, small).active) == 1  # one order: what their bag takes

    other = make_user(Role.RIDER)
    go_online(db, other, A)
    [group] = nearby.board(db, other).restaurants
    left = sum(t.order_count for t in group.batches) + (group.waiting.order_count if group.waiting else 0)
    assert left == 2  # the other two are still there for someone else


def test_take_now_says_so_when_the_trip_is_too_big_for_the_bag(db, ready, make_user):
    set_dispatch(batching_window_seconds=600)
    ready(A), ready(A)  # no rider online: the default trip size, 2, so they're grouped together at once
    small = make_user(Role.RIDER)
    riders.profile_for(db, small).max_orders = 1
    db.commit()
    go_online(db, small, A)
    restaurant_id = nearby.board(db, small).restaurants[0].restaurant_id
    with pytest.raises(Conflict, match="already grouped into a trip of 2; your bag takes 1"):
        nearby.take_ready(db, restaurant_id, small)


def test_take_now_after_someone_else_took_them(db, ready, make_user):
    set_dispatch(batching_window_seconds=600)
    ready(A)
    first, second = make_user(Role.RIDER), make_user(Role.RIDER)
    go_online(db, first, A)
    go_online(db, second, A)
    restaurant_id = nearby.board(db, second).restaurants[0].restaurant_id
    nearby.take_ready(db, restaurant_id, first)
    with pytest.raises(Conflict, match="Another rider has just taken these orders"):
        nearby.take_ready(db, restaurant_id, second)


def test_take_now_checks_range_like_any_take(db, ready, rider):
    set_dispatch(batching_window_seconds=600)
    ready(A)
    go_online(db, rider, FAR)
    restaurant_id = db.execute(select(Order.restaurant_id)).scalar_one()
    with pytest.raises(Conflict, match="outside your"):
        nearby.take_ready(db, restaurant_id, rider)
    assert db.execute(select(DeliveryBatch)).first() is None  # refused before batching anything
