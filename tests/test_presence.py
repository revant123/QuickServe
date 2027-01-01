"""The rider app's Redis heartbeat: a silent phone gets no offers, and loses one
it hasn't answered."""

import pytest
import redis

from app.core.config import get_settings
from app.core.redis import get_redis
from app.modules.delivery import dispatcher, presence, riders
from app.modules.delivery.model import AssignmentStatus, RiderAssignment
from app.modules.menu.repository import db_now
from app.modules.users.model import Role
from tests.helpers import go_online
from tests.test_delivery import A, dish, new_rider, order, ready  # noqa: F401 (fixtures)


def drop(rider):
    """What Redis does by itself 30 seconds after the last beat."""
    get_redis().delete(f"rider:online:{rider.id}")


def offers(db):
    db.expire_all()
    return [(a.rider_id, a.status, a.reason) for a in db.query(RiderAssignment).order_by(RiderAssignment.offered_at)]


def test_each_beat_lasts_30_seconds(new_rider):  # noqa: F811
    rider = new_rider()
    assert get_settings().rider_presence_ttl_seconds == 30
    get_redis().expire(f"rider:online:{rider.id}", 3)
    presence.beat(rider.id)
    assert 28 <= get_redis().ttl(f"rider:online:{rider.id}") <= 30


def test_an_offer_moves_on_when_the_riders_app_goes_silent(db, ready, new_rider):  # noqa: F811
    first, second = new_rider(), new_rider()
    ready(at=A)
    dispatcher.run(db)
    [(holder, status, _)] = offers(db)
    assert status is AssignmentStatus.OFFERED
    gone = first if holder == first.id else second
    other = second if gone is first else first

    dispatcher.run(db)
    assert len(offers(db)) == 1  # still beating: the offer stays

    drop(gone)
    report = dispatcher.run(db)  # seconds after the offer, well before its 45 s are up
    assert (report.offers_expired, report.offers_made) == (1, 1)
    assert offers(db) == [
        (gone.id, AssignmentStatus.EXPIRED, dispatcher.WENT_SILENT),
        (other.id, AssignmentStatus.OFFERED, None),
    ]


def test_a_silent_rider_is_not_offered_anything_until_the_app_is_back(db, ready, new_rider):  # noqa: F811
    rider = new_rider()
    drop(rider)  # still is_online, last seen just now: the 20-minute rule alone would offer
    ready(at=A)
    dispatcher.run(db)
    assert offers(db) == []
    presence.beat(rider.id)
    dispatcher.run(db)
    assert offers(db)[0][:2] == (rider.id, AssignmentStatus.OFFERED)


def test_going_offline_clears_the_heartbeat(db, new_rider):  # noqa: F811
    from app.modules.delivery.schema import RiderStatusIn

    rider = new_rider()
    riders.set_status(db, rider, RiderStatusIn(online=False))
    assert presence.silent([rider.id]) == {rider.id}


def test_without_redis_the_slower_rule_takes_over(db, new_rider, monkeypatch):  # noqa: F811
    rider = new_rider()

    class Down:
        def __getattr__(self, _):
            def fail(*a, **k):
                raise redis.ConnectionError("down")

            return fail

    monkeypatch.setattr(presence, "get_redis", Down)
    presence.beat(rider.id)  # doesn't raise
    assert presence.silent([rider.id]) == set()
    assert [p.user_id for p in dispatcher.free_riders(db, db_now(db), dispatcher.get_config(db))] == [rider.id]


@pytest.mark.parametrize("role, status", [(Role.RIDER, 204), (Role.CUSTOMER, 403)])
def test_heartbeat_endpoint(client, make_user, role, status):
    from tests.test_app_endpoints import login

    user = make_user(role)
    assert client.post("/api/v1/rider/heartbeat", headers=login(client, user.email)).status_code == status
    assert (presence.silent([user.id]) == set()) is (status == 204)


def test_the_demo_fleet_has_no_phone_to_go_quiet(db, make_user):
    from sqlalchemy import text

    robot = make_user(Role.RIDER)
    go_online(db, robot)
    db.execute(text("UPDATE users SET email = 'r1@fleet.quickserve.dev' WHERE id = :id"), {"id": robot.id})
    db.commit()
    drop(robot)
    assert dispatcher._silent(db, [robot.id]) == set()
