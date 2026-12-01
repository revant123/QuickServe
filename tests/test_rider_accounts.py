"""Rider Management phase 1: onboarding, verification, account status, the
directory and authorization (delivery/rider_accounts.py)."""

import pytest
from sqlalchemy import select

from app.core.exceptions import Conflict, Unprocessable
from app.modules.delivery import dispatcher, nearby, riders
from app.modules.delivery import rider_accounts as accounts
from app.modules.delivery.model import (
    AssignmentStatus,
    DocumentType,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
    RiderStatusChange,
    Vehicle,
    VerificationStatus,
)
from app.modules.delivery.rider_admin_schema import Availability, DirectorySort, OnboardIn, StatusAction
from app.modules.delivery.schema import RiderStatusIn
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.schema import GeoPoint
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.users.model import Role, User
from tests.conftest import TEST_PASSWORD
from tests.helpers import AT_RESTAURANT, go_online, order_payload

A = GeoPoint(lat=30.7333, lng=76.7794)
ACTIVE = RiderAccountStatus.ACTIVE


def login(client, user) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def bike(user, **over) -> OnboardIn:
    data = {
        "user_id": user.id,
        "phone": "98765 43210",
        "vehicle": Vehicle.BIKE,
        "max_orders": 2,
        "document_type": DocumentType.DRIVING_LICENCE,
        "document_last4": "4821",
        "vehicle_number": "ch01 ab 1234",
    }
    data.update(over)
    return OnboardIn(**data)


@pytest.fixture
def dish(make_item):
    return make_item("Dal Makhani", "240.00", stock=None, track_stock=False)


@pytest.fixture
def ready(db, restaurant, dish, owner, make_user):
    def _ready(at: GeoPoint = A):
        who = make_user()
        o = place_order(db, order_payload(restaurant, (dish, 1), location=at), who)
        pay(db, o.id, f"key-{o.id}", SimulatedOutcome.success, who)
        for status in (S.ACCEPTED, S.PREPARING, S.READY):
            change_status(db, o.id, status, owner)
        return db.get(Order, o.id, populate_existing=True)

    return _ready


def status_of(db, user) -> RiderAccountStatus:
    db.expire_all()
    return db.get(RiderProfile, user.id).account_status


# ---------- onboarding and verification ----------


def test_a_customer_is_onboarded_then_verified_before_riding(db, admin, customer):
    rider = accounts.onboard(db, bike(customer), admin)
    assert rider.rider_code.startswith("QSR-") and rider.phone == "+919876543210"
    assert rider.account_status is RiderAccountStatus.PENDING_VERIFICATION
    assert rider.availability is Availability.PENDING
    v = rider.verification
    assert (v.status, v.document_type, v.document_last4, v.vehicle_number) == (
        VerificationStatus.PENDING,
        DocumentType.DRIVING_LICENCE,
        "4821",
        "CH01AB1234",
    )
    db.expire_all()
    me = db.get(User, customer.id)
    assert me.role is Role.RIDER  # the same account: no duplicate

    with pytest.raises(Conflict, match="waiting for verification"):
        go_online(db, me, AT_RESTAURANT)

    rider = accounts.review_verification(db, customer.id, True, None, admin)
    assert rider.account_status is ACTIVE and rider.verification.status is VerificationStatus.VERIFIED
    assert rider.verification.reviewed_by == admin.name
    assert [h.to_status for h in rider.status_history] == [ACTIVE, RiderAccountStatus.PENDING_VERIFICATION]
    assert go_online(db, me, AT_RESTAURANT).is_online


def test_rejected_documents_need_a_reason_and_keep_the_rider_off_the_road(db, admin, customer):
    accounts.onboard(db, bike(customer), admin)
    with pytest.raises(Unprocessable, match="Say why"):
        accounts.review_verification(db, customer.id, False, None, admin)
    rider = accounts.review_verification(db, customer.id, False, "Licence photo unreadable", admin)
    assert rider.verification.status is VerificationStatus.REJECTED
    assert rider.verification.rejection_reason == "Licence photo unreadable"
    assert rider.account_status is RiderAccountStatus.PENDING_VERIFICATION
    with pytest.raises(Conflict, match="Verify this rider's documents"):
        accounts.change_status(db, customer.id, StatusAction.ACTIVATE, "Looks fine to me", admin)
    with pytest.raises(Conflict, match="nothing waiting to be verified"):
        accounts.review_verification(db, customer.id, True, None, admin)


def test_onboarding_rules(db, admin, customer, make_user, restaurant, dish, owner):
    # Only the last 4 characters of a document number are accepted, never the whole number.
    with pytest.raises(ValueError, match="last 4"):
        bike(customer, document_last4="DL0420110012345")
    # A motorbike needs a registration number and a driving licence; a bicycle needs neither.
    with pytest.raises(ValueError, match="registration"):
        bike(customer, vehicle_number=None)
    with pytest.raises(ValueError, match="driving licence"):
        bike(customer, document_type=DocumentType.AADHAAR)
    OnboardIn(**{**bike(customer).model_dump(), "vehicle": Vehicle.BICYCLE, "vehicle_number": None,
                 "document_type": DocumentType.AADHAAR})  # fmt: skip
    with pytest.raises(Unprocessable, match="10-digit"):
        accounts.onboard(db, bike(customer, phone="1234567890"), admin)

    # Not an owner or an existing rider...
    for who in (owner, make_user(Role.RIDER)):
        with pytest.raises(Conflict, match="Only a customer"):
            accounts.onboard(db, bike(who), admin)
    # ...not a customer with food on the way...
    place_order(db, order_payload(restaurant, (dish, 1), location=A), customer)
    with pytest.raises(Conflict, match="order in progress"):
        accounts.onboard(db, bike(customer), admin)
    # ...and not with someone else's phone number.
    other = make_user()
    accounts.onboard(db, bike(other), admin)
    third = make_user()
    with pytest.raises(Conflict, match="belongs to another account"):
        accounts.onboard(db, bike(third, phone="+91 98765-43210"), admin)


# ---------- suspend, reactivate, deactivate ----------


def test_a_suspended_rider_gets_no_work_until_reactivated(db, admin, rider, ready):
    go_online(db, rider, AT_RESTAURANT)
    ready(A)
    offer = riders.my_day(db, rider).offer
    assert offer is not None

    detail = accounts.change_status(db, rider.id, StatusAction.SUSPEND, "Three late deliveries this week", admin)
    assert detail.account_status is RiderAccountStatus.SUSPENDED and detail.availability is Availability.SUSPENDED
    db.expire_all()
    assert db.get(RiderAssignment, offer.assignment_id).status is AssignmentStatus.EXPIRED  # offer lapsed at once
    assert db.get(RiderProfile, rider.id).is_online is False
    with pytest.raises(Conflict, match="suspended"):
        go_online(db, rider, AT_RESTAURANT)
    assert nearby.board(db, rider).restaurants == []
    dispatcher.run(db, no_wait=True)
    assert riders.my_day(db, rider).offer is None  # the dispatcher skips them

    detail = accounts.change_status(db, rider.id, StatusAction.REACTIVATE, "Spoke to the rider; fine now", admin)
    assert detail.account_status is ACTIVE
    assert [(h.from_status, h.to_status) for h in detail.status_history[:2]] == [
        (RiderAccountStatus.SUSPENDED, ACTIVE),
        (ACTIVE, RiderAccountStatus.SUSPENDED),
    ]
    assert detail.status_history[1].reason == "Three late deliveries this week"
    assert go_online(db, rider, AT_RESTAURANT).is_online


def test_suspending_mid_trip_lets_the_rider_finish_but_deactivating_waits(db, admin, rider, ready):
    go_online(db, rider, AT_RESTAURANT)
    order = ready(A)
    dispatcher.accept(db, riders.my_day(db, rider).offer.assignment_id, rider)
    with pytest.raises(Conflict, match="carrying a delivery"):
        accounts.change_status(db, rider.id, StatusAction.DEACTIVATE, "Leaving the platform", admin)

    detail = accounts.change_status(db, rider.id, StatusAction.SUSPEND, "Customer complaint to look into", admin)
    assert detail.availability is Availability.SUSPENDED and detail.on_delivery
    # The food still gets delivered.
    change_status(db, order.id, S.OUT_FOR_DELIVERY, rider)
    code = db.get(Order, order.id, populate_existing=True).delivery_code
    change_status(db, order.id, S.DELIVERED, rider, delivery_code=code)
    with pytest.raises(Conflict, match="suspended"):
        riders.set_status(db, rider, RiderStatusIn(online=True))

    detail = accounts.change_status(db, rider.id, StatusAction.DEACTIVATE, "Leaving the platform", admin)
    assert detail.account_status is RiderAccountStatus.DEACTIVATED
    # History is kept: the delivery, its pay, and every status change.
    assert detail.completed_deliveries == 1 and detail.recent_deliveries[0].status is S.DELIVERED
    assert len(db.execute(select(RiderStatusChange).where(RiderStatusChange.user_id == rider.id)).all()) == 3
    assert accounts.change_status(db, rider.id, StatusAction.REACTIVATE, "Came back", admin).account_status is ACTIVE


def test_status_changes_that_make_no_sense_are_refused(db, admin, rider, customer):
    with pytest.raises(Conflict, match="Can't activate a rider who is active"):
        accounts.change_status(db, rider.id, StatusAction.ACTIVATE, "Already active", admin)
    with pytest.raises(Conflict, match="Can't reactivate"):
        accounts.change_status(db, rider.id, StatusAction.REACTIVATE, "Already active", admin)
    accounts.onboard(db, bike(customer), admin)
    with pytest.raises(Conflict, match="Can't suspend a rider who is pending verification"):
        accounts.change_status(db, customer.id, StatusAction.SUSPEND, "Not yet riding", admin)


def test_a_suspended_fleet_rider_stays_off_the_road(db, admin, restaurant):
    from app.modules.delivery import demo_fleet
    from scripts.seed import add_demo_fleet

    add_demo_fleet(db, TEST_PASSWORD)
    robot = db.execute(select(User).where(User.email.like("%@fleet.quickserve.dev"))).scalars().first()
    assert status_of(db, robot) is ACTIVE
    accounts.change_status(db, robot.id, StatusAction.SUSPEND, "Checking the simulator", admin)
    demo_fleet.tick(db)
    db.expire_all()
    assert db.get(RiderProfile, robot.id).is_online is False


# ---------- the directory ----------


def test_directory_search_filter_sort_and_pages(db, admin, make_user, customer, ready):
    people = [make_user(Role.RIDER) for _ in range(4)]
    for i, p in enumerate(people):
        p.name = ["Asha Rani", "Bilal Khan", "Charan Dev", "Divya Joshi"][i]
        p.phone = f"+91981234567{i}"
    db.commit()
    accounts.onboard(db, bike(customer, phone="9000011111"), admin)  # a fifth, pending
    go_online(db, people[0], AT_RESTAURANT)
    ready(A)
    dispatcher.accept(db, riders.my_day(db, people[0]).offer.assignment_id, people[0])  # Asha is on delivery
    go_online(db, people[1], A)  # Bilal is available
    accounts.change_status(db, people[3].id, StatusAction.SUSPEND, "Investigating a report", admin)

    def names(**kw):
        return [r.name for r in accounts.directory(db, **kw).items]

    code = db.get(RiderProfile, people[2].id).rider_code
    assert names(q="bilal") == ["Bilal Khan"]
    assert names(q=code) == ["Charan Dev"]
    assert names(q="98123 45673") == ["Divya Joshi"]  # phone digits, spaces ignored
    assert names(availability=[Availability.ON_DELIVERY]) == ["Asha Rani"]
    assert names(availability=[Availability.AVAILABLE]) == ["Bilal Khan"]
    assert names(availability=[Availability.SUSPENDED]) == ["Divya Joshi"]
    assert names(verification=VerificationStatus.PENDING) == [customer.name]
    assert names(sort=DirectorySort.NAME, descending=False)[:2] == ["Asha Rani", "Bilal Khan"]

    page = accounts.directory(db, sort=DirectorySort.NAME, descending=False, page=2, page_size=2)
    assert page.total == 5 and [r.name for r in page.items] == ["Charan Dev", "Divya Joshi"]
    asha = accounts.directory(db, q="asha").items[0]
    assert (asha.total_deliveries, asha.completed_deliveries, asha.cancelled_deliveries) == (1, 0, 0)
    assert asha.on_delivery and not asha.is_demo_fleet and asha.rating_avg is None

    s = accounts.summary(db)
    assert (s.total, s.on_delivery, s.available, s.suspended, s.pending, s.awaiting_verification) == (5, 1, 1, 1, 1, 1)


# ---------- authorization ----------


def test_only_admins_can_use_rider_management(client, db, admin, customer, rider, owner):
    paths = [
        ("GET", "/api/v1/admin/riders", None),
        ("GET", "/api/v1/admin/riders/summary", None),
        ("GET", f"/api/v1/admin/riders/{rider.id}", None),
        ("POST", f"/api/v1/admin/riders/{rider.id}/status", {"action": "SUSPEND", "reason": "Not allowed here"}),
        ("POST", f"/api/v1/admin/riders/{rider.id}/verification", {"approve": True}),
        ("POST", "/api/v1/admin/riders/onboard", bike(customer).model_dump(mode="json")),
    ]
    for who in (customer, rider, owner):
        h = login(client, who)
        for method, path, body in paths:
            assert client.request(method, path, json=body, headers=h).status_code == 403, (who.role, path)
    for method, path, body in paths:
        assert client.request(method, path, json=body).status_code == 401
    assert status_of(db, rider) is ACTIVE

    boss = login(client, admin)
    assert client.get("/api/v1/admin/riders", headers=boss).json()["total"] == 1
    short = client.post(
        f"/api/v1/admin/riders/{rider.id}/status", json={"action": "SUSPEND", "reason": "x"}, headers=boss
    )
    assert short.status_code == 422  # a reason is required
    me = client.post(
        f"/api/v1/admin/riders/{admin.id}/status", json={"action": "SUSPEND", "reason": "Myself"}, headers=boss
    )
    assert me.status_code == 409


def test_the_rider_app_is_told_why_it_cannot_go_online(client, db, admin, customer):
    accounts.onboard(db, bike(customer), admin)
    h = login(client, customer)
    assert client.get("/api/v1/rider/me", headers=h).json()["account_status"] == "PENDING_VERIFICATION"
    r = client.put("/api/v1/rider/status", json={"online": True, "location": {"lat": 30.73, "lng": 76.78}}, headers=h)
    assert r.status_code == 409 and "waiting for verification" in r.json()["detail"]
