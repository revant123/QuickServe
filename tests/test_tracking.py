"""Live rider tracking and investigation alerts (delivery/tracking.py, phase 3).

Time is moved by shifting rows into the past (the detector reads the database
clock), the same way test_demo_fleet.py does. Places: the restaurant is in
Sector 17; the customer (A, the drop) is ~1 km south-west; MIDWAY sits on the
straight line between them, ~400 m from each; FAR is 5 km north.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app.core.exceptions import Conflict
from app.database.session import transaction
from app.modules.delivery import demo_fleet, riders, tracking
from app.modules.delivery.model import (
    AlertKind,
    LocationSource,
    ReportStatus,
    RiderAlert,
    RiderAlertEvent,
    RiderLocationPing,
)
from app.modules.delivery.schema import RiderStatusIn
from app.modules.delivery.tracking_schema import LocationIn
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status
from app.modules.users.model import Role
from scripts.seed import add_demo_fleet
from tests import test_nearby
from tests.conftest import TEST_PASSWORD, set_dispatch
from tests.helpers import AT_RESTAURANT, give_to, go_online

A, FAR = test_nearby.A, test_nearby.FAR
dish, ready = test_nearby.dish, test_nearby.ready  # the same fixtures
MIDWAY = LocationIn(lat=30.7365, lng=76.7810, source="GPS", accuracy_m=10)


def gps(lat, lng, accuracy=10) -> LocationIn:
    return LocationIn(lat=lat, lng=lng, source="GPS", accuracy_m=accuracy)


def points(db, rider):
    db.expire_all()
    return list(
        db.execute(
            select(RiderLocationPing).where(RiderLocationPing.rider_id == rider.id).order_by(RiderLocationPing.id)
        ).scalars()
    )


def alerts(db, kind=None):
    db.expire_all()
    q = select(RiderAlert)
    if kind is not None:
        q = q.where(RiderAlert.kind == kind)
    return list(db.execute(q).scalars())


def sql(db, statement, **params):
    db.execute(text(statement), params)
    db.commit()


def put_point(db, rider, where: LocationIn, minutes_ago: float, source=LocationSource.GPS):
    """A point recorded `minutes_ago` (as if the app had sent it then)."""
    with transaction(db):
        at = db_now(db) - timedelta(minutes=minutes_ago)
        db.add(
            RiderLocationPing(
                rider_id=rider.id,
                recorded_at=at,
                latitude=Decimal(str(where.lat)),
                longitude=Decimal(str(where.lng)),
                accuracy_m=getattr(where, "accuracy_m", None),
                source=source,
                on_delivery=True,
            )
        )


@pytest.fixture
def on_trip(db, ready, rider):
    """The rider has accepted a one-order trip (restaurant -> A), started 20 min
    ago, and the app has just reported in (so nothing is "lost")."""
    order = ready(A)
    give_to(db, order.id, rider)
    sql(db, "UPDATE rider_assignments SET accepted_at = now() - interval '20 minutes' WHERE status = 'ACCEPTED'")
    sql(db, "DELETE FROM rider_location_pings")
    return db.get(Order, order.id, populate_existing=True)


def token(client, user):
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---------- what is recorded, and when ----------


def test_nothing_is_recorded_while_offline_and_online_points_are_throttled(db, rider):
    riders.heartbeat(db, rider, gps(30.7398, 76.7827))  # offline: the location is kept, no history
    assert points(db, rider) == []

    go_online(db, rider, AT_RESTAURANT)
    riders.heartbeat(db, rider, gps(30.7398, 76.7827, accuracy=12))
    riders.heartbeat(db, rider, gps(30.7399, 76.7828))  # a second later: too soon, not kept
    [p] = points(db, rider)
    assert p.source is LocationSource.GPS and p.accuracy_m == 12 and p.on_delivery is False

    sql(db, "UPDATE rider_location_pings SET recorded_at = recorded_at - interval '11 seconds'")
    riders.heartbeat(db, rider, A)  # an app that doesn't say: a hand-picked area
    assert [p.source for p in points(db, rider)] == [LocationSource.GPS, LocationSource.MANUAL]

    riders.set_status(db, rider, RiderStatusIn(online=False))
    sql(db, "UPDATE rider_location_pings SET recorded_at = recorded_at - interval '1 minute'")
    riders.heartbeat(db, rider, gps(30.7398, 76.7827))
    assert len(points(db, rider)) == 2  # offline again: nothing new


def test_a_rider_sees_their_own_points_and_nobody_elses(db, client, rider, make_user):
    other = make_user(Role.RIDER)
    for who in (rider, other):
        go_online(db, who, AT_RESTAURANT)
        riders.heartbeat(db, who, gps(30.7398, 76.7827))
    body = client.get("/api/v1/rider/my-locations", headers=token(client, rider)).json()
    assert body["sharing"] is True and body["retention_days"] == 30
    assert len(body["points"]) == 1 and body["points"][0]["source"] == "GPS"


def test_old_points_are_deleted_and_alerts_keep_their_evidence(db, on_trip, rider):
    put_point(db, rider, MIDWAY, minutes_ago=31 * 24 * 60)
    put_point(db, rider, MIDWAY, minutes_ago=5)
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '30 minutes'")
    tracking.detect(db)
    assert tracking.purge_old_locations(db) == 1
    assert len(points(db, rider)) == 1
    assert len(alerts(db, AlertKind.DELAYED)) == 1  # untouched by the clean-up


# ---------- alerts: signals, generously judged ----------


def test_no_location_during_a_delivery_is_flagged_once_and_clears_when_it_returns(db, on_trip, rider):
    assert tracking.detect(db) == 0  # just reported in
    sql(db, "UPDATE rider_profiles SET last_seen_at = now() - interval '6 minutes'")
    assert tracking.detect(db) == 1
    assert tracking.detect(db) == 0  # the same alert, refreshed, not a second one
    [alert] = alerts(db, AlertKind.GPS_LOST)
    assert alert.status is ReportStatus.OPEN and alert.still_happening and alert.batch_id is not None
    [event] = db.execute(select(RiderAlertEvent)).scalars().all()
    assert event.admin_id is None and event.note.startswith("Noticed automatically")

    riders.heartbeat(db, rider, MIDWAY)  # the phone is back
    tracking.detect(db)
    [alert] = alerts(db, AlertKind.GPS_LOST)
    assert alert.status is ReportStatus.OPEN and not alert.still_happening  # still there for an admin to review


def test_a_long_stop_away_from_the_restaurant_and_the_door_is_flagged(db, on_trip, rider):
    for i in range(23):  # every 30 s for 11 minutes, wobbling a few metres
        put_point(db, rider, gps(30.7365 + (i % 2) * 0.00005, 76.7810), minutes_ago=11 - i * 0.5)
    assert tracking.detect(db) == 1
    [alert] = alerts(db)
    assert alert.kind is AlertKind.LONG_STOP and alert.metric >= 10 and alert.latitude is not None


def test_waiting_at_the_restaurant_is_the_job_not_a_stop(db, on_trip, rider):
    for i in range(23):
        put_point(db, rider, gps(AT_RESTAURANT.lat, AT_RESTAURANT.lng), minutes_ago=11 - i * 0.5)
    assert tracking.detect(db) == 0


def test_a_stop_with_poor_gps_accuracy_is_not_called_a_stop_too_early(db, on_trip, rider):
    for i in range(15):  # 7 minutes: short of the 10-minute threshold
        put_point(db, rider, MIDWAY, minutes_ago=7 - i * 0.5)
    assert tracking.detect(db) == 0


def test_leaving_the_planned_route_is_flagged_only_when_clearly_off_it(db, on_trip, rider):
    put_point(db, rider, gps(FAR.lat, FAR.lng), minutes_ago=2)
    put_point(db, rider, gps(FAR.lat, FAR.lng), minutes_ago=0.5)
    assert tracking.detect(db) == 1
    [alert] = alerts(db)
    assert alert.kind is AlertKind.ROUTE_DEVIATION and alert.metric > 4


def test_a_far_point_with_a_huge_accuracy_circle_or_a_manual_spot_is_not_a_detour(db, on_trip, rider):
    put_point(db, rider, gps(FAR.lat, FAR.lng, accuracy=2500), minutes_ago=2)
    put_point(db, rider, gps(FAR.lat, FAR.lng, accuracy=2500), minutes_ago=0.5)
    assert tracking.detect(db) == 0  # 3 x 2.5 km: the phone isn't sure enough
    sql(db, "DELETE FROM rider_location_pings")
    put_point(db, rider, FAR, minutes_ago=2, source=LocationSource.MANUAL)
    put_point(db, rider, FAR, minutes_ago=0.5, source=LocationSource.MANUAL)
    assert tracking.detect(db) == 0


def test_a_trip_well_past_its_promised_time_is_flagged(db, on_trip, rider):
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '5 minutes'")
    assert tracking.detect(db) == 0  # inside the 10-minute grace
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '25 minutes'")
    assert tracking.detect(db) == 1
    assert alerts(db)[0].kind is AlertKind.DELAYED


def test_marking_delivered_far_from_the_door_is_flagged_but_only_with_gps(db, on_trip, rider):
    change_status(db, on_trip.id, S.OUT_FOR_DELIVERY, rider)
    put_point(db, rider, gps(FAR.lat, FAR.lng), minutes_ago=1)
    change_status(db, on_trip.id, S.DELIVERED, rider, delivery_code=on_trip.delivery_code)
    [alert] = alerts(db)
    assert alert.kind is AlertKind.COMPLETED_FAR and alert.order_id == on_trip.id and alert.metric > 4


def test_delivered_at_the_door_or_without_gps_raises_nothing(db, ready, rider):
    near, blind = ready(A), ready(A)
    for order, point in ((near, gps(A.lat, A.lng, accuracy=30)), (blind, None)):
        give_to(db, order.id, rider)
        change_status(db, order.id, S.OUT_FOR_DELIVERY, rider)
        sql(db, "DELETE FROM rider_location_pings")
        if point:
            put_point(db, rider, point, minutes_ago=0.5)
        code = db.get(Order, order.id, populate_existing=True).delivery_code
        change_status(db, order.id, S.DELIVERED, rider, delivery_code=code)
    assert alerts(db) == []


def test_alerts_from_a_finished_trip_stop_happening(db, on_trip, rider):
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '30 minutes'")
    tracking.detect(db)
    change_status(db, on_trip.id, S.OUT_FOR_DELIVERY, rider)
    change_status(db, on_trip.id, S.DELIVERED, rider, delivery_code=on_trip.delivery_code)
    tracking.detect(db)
    [alert] = alerts(db)
    assert alert.status is ReportStatus.OPEN and not alert.still_happening


# ---------- investigating ----------


def test_an_admin_works_an_alert_through_with_notes_and_never_touches_the_account(db, on_trip, rider, admin):
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '30 minutes'")
    tracking.detect(db)
    [alert] = alerts(db)
    tracking.update_alert(db, alert.id, ReportStatus.INVESTIGATING, "Calling the rider", admin)
    done = tracking.update_alert(db, alert.id, ReportStatus.RESOLVED, "Restaurant was 20 min late", admin)
    assert [e.by for e in done.events] == ["System", admin.name, admin.name]
    with pytest.raises(Conflict, match="reopen it first"):
        tracking.update_alert(db, alert.id, ReportStatus.DISMISSED, "Changed my mind", admin)
    again = tracking.update_alert(db, alert.id, ReportStatus.INVESTIGATING, "Customer called back", admin)
    assert again.status is ReportStatus.INVESTIGATING
    db.expire_all()
    assert riders.profile_for(db, rider).account_status.value == "ACTIVE"

    page = tracking.alert_page(db)
    assert page.total == 1 and page.open == 1
    assert tracking.alert_page(db, [ReportStatus.RESOLVED]).total == 0


# ---------- the admin's live picture ----------


def test_the_live_view_shows_riders_on_shift_with_their_trip_and_route(db, on_trip, rider, make_user):
    idle, offline = make_user(Role.RIDER), make_user(Role.RIDER)
    go_online(db, idle, AT_RESTAURANT)
    riders.profile_for(db, offline)
    riders.heartbeat(db, rider, MIDWAY)

    live = {r.user_id: r for r in tracking.active_riders(db)}
    assert set(live) == {rider.id, idle.id}  # offline riders aren't tracked
    me = live[rider.id]
    assert me.location_source is LocationSource.GPS and me.accuracy_m == 10 and not me.tracking_lost
    assert me.trip.restaurant == "Sharma Dhaba" and [s.order_id for s in me.trip.stops] == [on_trip.id]
    assert me.trip.eta_at is not None and me.trip.picked_up is False
    assert live[idle.id].trip is None

    detail = tracking.rider_track(db, rider.id)
    assert len(detail.planned_route) == 2  # restaurant, then the door
    assert [(p.lat, p.lng) for p in detail.actual_route] == [(MIDWAY.lat, MIDWAY.lng)]


def test_only_admins_can_see_tracking_and_alerts(db, client, on_trip, rider, customer, admin):
    urls = ["/api/v1/admin/tracking/riders", f"/api/v1/admin/tracking/riders/{rider.id}", "/api/v1/admin/rider-alerts"]
    for who in (customer, rider):
        h = token(client, who)
        assert {client.get(u, headers=h).status_code for u in urls} == {403}
    h = token(client, admin)
    assert {client.get(u, headers=h).status_code for u in urls} == {200}
    assert client.get("/api/v1/rider/my-locations", headers=token(client, customer)).status_code == 403

    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '30 minutes'")
    tracking.detect(db)
    alert_id = alerts(db)[0].id
    r = client.patch(f"/api/v1/admin/rider-alerts/{alert_id}", json={"status": "RESOLVED", "note": ""}, headers=h)
    assert r.status_code == 422  # a note is required
    r = client.patch(
        f"/api/v1/admin/rider-alerts/{alert_id}", json={"status": "RESOLVED", "note": "Kitchen delay"}, headers=h
    )
    assert r.status_code == 200 and r.json()["status"] == "RESOLVED"


# ---------- the demo fleet ----------


def test_fleet_riders_leave_simulated_points_along_the_way(db, restaurant, ready):
    set_dispatch(batching_window_seconds=0)
    add_demo_fleet(db, "fleet-pass-12345")
    order = ready(A)
    sql(db, "UPDATE rider_assignments SET offered_at = offered_at - interval '36 seconds'")
    demo_fleet.tick(db)  # accepts
    sql(db, "UPDATE orders SET rider_assigned_at = now() - interval '3 minutes' WHERE id = :id", id=order.id)
    demo_fleet.tick(db)  # picks up (and leaves a point at the restaurant)
    sql(db, "DELETE FROM rider_location_pings")
    sql(
        db,
        "UPDATE order_status_events SET created_at = now() - interval '1 minute'"
        " WHERE order_id = :id AND to_status = 'OUT_FOR_DELIVERY'",
        id=order.id,
    )
    demo_fleet.tick(db)  # on the way: about halfway to the door
    db.expire_all()
    [p] = db.execute(select(RiderLocationPing)).scalars().all()
    assert p.source is LocationSource.SIMULATED and p.on_delivery
    rider_id = db.get(Order, order.id).rider_id
    me = next(r for r in tracking.active_riders(db) if r.user_id == rider_id)
    assert me.is_demo_fleet and me.location_source is LocationSource.SIMULATED
    assert float(p.latitude) < float(restaurant.latitude) and float(p.latitude) > A.lat  # between them
    assert db.execute(select(func.count()).select_from(RiderAlert)).scalar_one() == 0
