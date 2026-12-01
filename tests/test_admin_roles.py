"""Admins switching an account between customer and rider (users/admin.py)."""

import pytest
from sqlalchemy import select

from app.core.exceptions import Conflict
from app.database.session import transaction
from app.modules.delivery import dispatcher, riders
from app.modules.delivery.model import AssignmentStatus, RiderAssignment, RiderProfile
from app.modules.delivery.rider_accounts import start_active
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.schema import GeoPoint
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.users import admin as people
from app.modules.users.model import Role, RoleChange, User
from tests.conftest import TEST_PASSWORD
from tests.helpers import AT_RESTAURANT, go_online, order_payload

A = GeoPoint(lat=30.7333, lng=76.7794)


def login(client, user) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def dish(make_item):
    return make_item("Dal Makhani", "240.00", stock=None, track_stock=False)


def role_of(db, user) -> Role:
    db.expire_all()
    return db.get(User, user.id).role


# ---------- the API ----------


def test_an_admin_makes_a_customer_a_rider_and_it_applies_at_once(client, db, customer, admin):
    them, boss = login(client, customer), login(client, admin)
    assert client.get("/api/v1/rider/me", headers=them).status_code == 403  # a customer, for now

    r = client.patch(f"/api/v1/admin/users/{customer.id}/role", json={"role": "RIDER"}, headers=boss)
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "RIDER" and r.json()["rider_online"] is False

    # The same token, no new login: roles are read from the database on every request.
    me = client.get("/api/v1/rider/me", headers=them)
    assert me.status_code == 200 and me.json()["online"] is False and me.json()["location"] is None
    assert client.get("/api/v1/users/me", headers=them).json()["role"] == "RIDER"
    [change] = db.execute(select(RoleChange)).scalars()
    assert (change.user_id, change.changed_by, change.from_role, change.to_role) == (
        customer.id,
        admin.id,
        Role.CUSTOMER,
        Role.RIDER,
    )

    # ...and back.
    r = client.patch(f"/api/v1/admin/users/{customer.id}/role", json={"role": "CUSTOMER"}, headers=boss)
    assert r.json()["role"] == "CUSTOMER" and r.json()["rider_online"] is None
    assert client.get("/api/v1/rider/me", headers=them).status_code == 403
    assert people.history(db, customer.id) == 2


def test_only_admins_can_see_or_switch_accounts(client, customer, rider, owner):
    for who in (customer, rider, owner):
        h = login(client, who)
        assert client.get("/api/v1/admin/users", headers=h).status_code == 403
        assert (
            client.patch(f"/api/v1/admin/users/{customer.id}/role", json={"role": "RIDER"}, headers=h).status_code
            == 403
        )
    assert client.get("/api/v1/admin/users").status_code == 401


def test_only_customer_and_rider_can_be_switched(client, db, admin, owner, make_user):
    boss = login(client, admin)
    # Not to owner or admin: those are refused by the request schema...
    for role in ("ADMIN", "RESTAURANT_OWNER"):
        assert (
            client.patch(f"/api/v1/admin/users/{owner.id}/role", json={"role": role}, headers=boss).status_code == 422
        )
    # ...and an owner or another admin can't be turned into a rider either.
    other_admin = make_user(Role.ADMIN)
    for who in (owner, other_admin):
        r = client.patch(f"/api/v1/admin/users/{who.id}/role", json={"role": "RIDER"}, headers=boss)
        assert r.status_code == 409 and "Only customer and rider" in r.json()["detail"]
    r = client.patch(f"/api/v1/admin/users/{admin.id}/role", json={"role": "RIDER"}, headers=boss)
    assert r.status_code == 409 and "your own account" in r.json()["detail"]
    assert role_of(db, owner) is Role.RESTAURANT_OWNER and role_of(db, admin) is Role.ADMIN
    assert db.execute(select(RoleChange)).first() is None


def test_switching_to_the_same_role_changes_nothing(db, admin, rider):
    assert people.change_role(db, rider.id, Role.RIDER, admin).role is Role.RIDER
    assert people.history(db, rider.id) == 0


def test_search_by_name_or_email_and_role(client, db, admin, make_user):
    arushi = make_user()
    arushi.name, arushi.email = "Arushi Sharma", "arushi@example.com"
    under = make_user()
    under.name, under.email = "Under_score", "under@example.com"
    make_user(Role.RIDER)
    db.commit()
    boss = login(client, admin)

    def found(**params):
        return [u["email"] for u in client.get("/api/v1/admin/users", params=params, headers=boss).json()]

    assert found(q="arushi") == ["arushi@example.com"]
    assert found(q="SHARMA") == ["arushi@example.com"]  # case-insensitive
    assert found(q="_") == ["under@example.com"]  # % and _ are matched literally, not as wildcards
    assert found(q="%") == []
    assert all(
        u["role"] == "RIDER" for u in client.get("/api/v1/admin/users", params={"role": "RIDER"}, headers=boss).json()
    )


# ---------- what a switch must not strand ----------


def test_a_customer_with_an_order_in_progress_waits(db, admin, restaurant, dish, owner, customer):
    order = place_order(db, order_payload(restaurant, (dish, 1), location=A), customer)
    with pytest.raises(Conflict, match="has an order in progress"):
        people.change_role(db, customer.id, Role.RIDER, admin)  # PLACED, waiting for payment
    pay(db, order.id, "k1", SimulatedOutcome.success, customer)
    change_status(db, order.id, S.REJECTED, owner)
    assert people.change_role(db, customer.id, Role.RIDER, admin).role is Role.RIDER  # finished: fine now


def test_a_rider_carrying_a_delivery_waits_and_an_open_offer_lapses(db, admin, restaurant, dish, owner, customer):
    rider = db.get(User, people.change_role(db, customer.id, Role.RIDER, admin).id)
    # A new rider waits for verification and can't go online until then.
    with pytest.raises(Conflict, match="waiting for verification"):
        go_online(db, rider, AT_RESTAURANT)
    with transaction(db):
        start_active(db, rider, "Documents checked in the test")
    buyer = User(name="Buyer", email="buyer@example.com", password_hash="x", role=Role.CUSTOMER)
    db.add(buyer)
    db.commit()
    go_online(db, rider, AT_RESTAURANT)
    o = place_order(db, order_payload(restaurant, (dish, 1), location=A), buyer)
    pay(db, o.id, "k2", SimulatedOutcome.success, buyer)
    for status in (S.ACCEPTED, S.PREPARING, S.READY):
        change_status(db, o.id, status, owner)
    offer = riders.my_day(db, rider).offer
    assert offer is not None

    # Offered but not yet accepted: switching back is fine, and the offer lapses.
    assert people.change_role(db, rider.id, Role.CUSTOMER, admin).role is Role.CUSTOMER
    db.expire_all()
    assert db.get(RiderAssignment, offer.assignment_id).status is AssignmentStatus.EXPIRED
    assert db.get(RiderProfile, rider.id).is_online is False

    # Make them a rider again and let them accept: now they're carrying it.
    people.change_role(db, rider.id, Role.RIDER, admin)
    go_online(db, rider, AT_RESTAURANT)
    dispatcher.run(db, no_wait=True)
    dispatcher.accept(db, riders.my_day(db, rider).offer.assignment_id, rider)
    with pytest.raises(Conflict, match="is carrying a delivery"):
        people.change_role(db, rider.id, Role.CUSTOMER, admin)
    assert role_of(db, rider) is Role.RIDER
