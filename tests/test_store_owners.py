"""Store Manager Management: store-owner accounts, store assignments and the
rule that an owner reaches only the stores assigned to them (stores/)."""

import io
import struct
import zlib

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import Conflict, Forbidden, NotFound, Unprocessable
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.restaurants.model import Restaurant
from app.modules.restaurants.service import ensure_can_manage
from app.modules.stores import performance, service
from app.modules.stores.model import (
    AssignmentAction,
    OwnerAccountStatus,
    StoreAssignmentEvent,
    StoreManagerAssignment,
)
from app.modules.users.model import Role, RoleChange, User
from tests.conftest import SECTOR_17, TEST_PASSWORD
from tests.helpers import order_payload, rider_steps

A = OwnerAccountStatus


def login(client, user: User, password: str = TEST_PASSWORD) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": password})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def png(size: int = 1) -> bytes:
    """A real (tiny) PNG, built by hand: signature, IHDR, IDAT, IEND."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def store(db):
    """Make an unassigned store."""

    def _make(name: str) -> Restaurant:
        r = Restaurant(name=name, address=f"{name}, Chandigarh", latitude=SECTOR_17[0], longitude=SECTOR_17[1])
        db.add(r)
        db.commit()
        return r

    return _make


def assignments(db, store_id) -> list[tuple[str, bool]]:
    db.expire_all()
    rows = db.execute(
        select(User.name, StoreManagerAssignment.is_primary)
        .join(User, User.id == StoreManagerAssignment.manager_id)
        .where(StoreManagerAssignment.store_id == store_id)
        .order_by(User.name)
    ).all()
    return [tuple(r) for r in rows]


# ---------- accounts ----------


def test_an_admin_creates_an_owner_who_must_choose_a_password(client, db, admin):
    h = login(client, admin)
    r = client.post(
        "/api/v1/admin/store-owners",
        json={"name": "Neha Rao", "email": "Neha@Shop.in", "phone": "98765 43210"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    owner, temporary = body["owner"], body["temporary_password"]
    assert owner["owner_code"].startswith("QSO-") and owner["account_status"] == "ACTIVE"
    assert owner["email"] == "neha@shop.in" and owner["phone"] == "+919876543210" and owner["must_change_password"]
    assert len(temporary) >= 16
    stored = db.execute(select(User.password_hash).where(User.email == "neha@shop.in")).scalar_one()
    assert temporary not in stored  # only the hash is kept

    again = client.post(
        "/api/v1/admin/store-owners", json={"name": "N", "email": "neha@shop.in", "phone": "+919000000001"}, headers=h
    )
    assert again.status_code == 409 and "convert" in again.json()["detail"]  # no duplicate accounts

    oh = login(client, User(email="neha@shop.in"), temporary)
    assert client.get("/api/v1/store-owner/me", headers=oh).status_code == 403  # password first
    bad = {"current_password": "wrong-password", "new_password": "my-own-password"}
    assert client.post("/api/v1/auth/change-password", json=bad, headers=oh).status_code == 401
    good = {"current_password": temporary, "new_password": "my-own-password"}
    assert client.post("/api/v1/auth/change-password", json=good, headers=oh).status_code == 204
    me = client.get("/api/v1/store-owner/me", headers=oh).json()
    assert me["owner_code"] == owner["owner_code"] and me["stores"] == []


def test_converting_a_customer_keeps_the_same_account_and_its_orders(
    db, client, admin, customer, restaurant, make_item
):
    item = make_item("Dal Makhani", "240.00", stock=10)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    with pytest.raises(Conflict, match="order in progress"):
        service.convert_customer(db, customer.id, "98765 43210", admin)
    change_status(db, order.id, S.CANCELLED, customer, note="Changed my mind")

    with pytest.raises(Unprocessable, match="phone"):
        service.convert_customer(db, customer.id, None, admin)
    detail = service.convert_customer(db, customer.id, "98765 43210", admin)
    db.expire_all()
    assert detail.user_id == customer.id and db.get(User, customer.id).role is Role.STORE_OWNER
    assert db.execute(select(func.count()).select_from(User).where(User.email == customer.email)).scalar_one() == 1
    assert db.execute(select(func.count()).where(text(f"customer_id = '{order.customer_id}'")).select_from(
        text("orders"))).scalar_one() == 1  # fmt: skip
    [change] = db.execute(select(RoleChange).where(RoleChange.user_id == customer.id)).scalars()
    assert change.to_role is Role.STORE_OWNER and change.changed_by == admin.id
    assert [h.to_status for h in detail.status_history] == [A.ACTIVE]


def test_only_customers_can_be_converted(db, admin, rider):
    with pytest.raises(Conflict, match="Only customer accounts"):
        service.convert_customer(db, rider.id, "98765 43210", admin)
    with pytest.raises(Conflict, match="Only customer accounts"):
        service.convert_customer(db, admin.id, "98765 43210", admin)


# ---------- assignment policy ----------


def test_first_manager_is_primary_others_are_additional_and_primary_can_move(db, admin, make_user, store):
    shop = store("Pal Dhaba")
    neha, om = make_user(Role.STORE_OWNER), make_user(Role.STORE_OWNER)
    service.assign(db, neha.id, [shop.id], False, admin)
    service.assign(db, om.id, [shop.id], False, admin)
    assert assignments(db, shop.id) == [(neha.name, True), (om.name, False)]

    service.assign(db, om.id, [shop.id], False, admin)  # assigning again changes nothing
    service.assign(db, om.id, [shop.id], True, admin)  # make Om the primary
    assert assignments(db, shop.id) == [(neha.name, False), (om.name, True)]
    actions = list(
        db.execute(
            select(StoreAssignmentEvent.action).where(StoreAssignmentEvent.store_id == shop.id).order_by(StoreAssignmentEvent.created_at, StoreAssignmentEvent.id)
        ).scalars()
    )  # fmt: skip
    assert actions.count(AssignmentAction.PRIMARY_SET) == 2 and actions.count(AssignmentAction.PRIMARY_UNSET) == 1


def test_the_database_allows_only_one_primary_per_store(db, make_user, store):
    shop = store("Pal Dhaba")
    a, b = make_user(Role.STORE_OWNER), make_user(Role.STORE_OWNER)
    db.add_all(
        [
            StoreManagerAssignment(manager_id=a.id, store_id=shop.id, is_primary=True),
            StoreManagerAssignment(manager_id=b.id, store_id=shop.id, is_primary=True),
        ]
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_removing_the_primary_needs_a_successor_and_the_only_manager_cant_be_removed(db, admin, make_user, store):
    shop = store("Pal Dhaba")
    neha, om = make_user(Role.STORE_OWNER), make_user(Role.STORE_OWNER)
    service.assign(db, neha.id, [shop.id], False, admin)
    with pytest.raises(Conflict, match="only manager"):
        service.remove(db, neha.id, shop.id, admin)
    service.assign(db, om.id, [shop.id], False, admin)
    with pytest.raises(Conflict, match="choose who becomes primary"):
        service.remove(db, neha.id, shop.id, admin)
    service.remove(db, neha.id, shop.id, admin, new_primary_id=om.id)
    assert assignments(db, shop.id) == [(om.name, True)]


def test_reassigning_moves_the_store_and_its_primary_role(db, admin, make_user, store):
    shop = store("Pal Dhaba")
    neha, om = make_user(Role.STORE_OWNER), make_user(Role.STORE_OWNER)
    service.assign(db, neha.id, [shop.id], False, admin)
    row = service.reassign(db, shop.id, neha.id, om.id, admin)
    assert [(m.name, m.is_primary) for m in row.managers] == [(om.name, True)]
    assert not row.needs_attention
    history = service.detail(db, neha.id).assignment_history
    assert {e.action for e in history} == {AssignmentAction.ASSIGNED, AssignmentAction.PRIMARY_SET,
                                           AssignmentAction.PRIMARY_UNSET, AssignmentAction.REMOVED}  # fmt: skip


def test_only_active_owners_get_stores(db, admin, make_user, store):
    shop = store("Pal Dhaba")
    neha = make_user(Role.STORE_OWNER)
    service.change_status(db, neha.id, A.SUSPENDED, "Documents expired", admin)
    with pytest.raises(Conflict, match="suspended"):
        service.assign(db, neha.id, [shop.id], False, admin)


def test_deactivating_is_refused_for_a_primary_and_removes_other_assignments(db, admin, make_user, store):
    main, side = store("Pal Dhaba"), store("Sharma Sweets")
    neha, om = make_user(Role.STORE_OWNER), make_user(Role.STORE_OWNER)
    service.assign(db, om.id, [side.id], False, admin)  # Om is primary of Sharma Sweets
    service.assign(db, neha.id, [main.id, side.id], False, admin)  # Neha: primary of Pal, additional at Sharma
    with pytest.raises(Conflict, match="primary manager of Pal Dhaba"):
        service.change_status(db, neha.id, A.DEACTIVATED, "Left the business", admin)
    service.reassign(db, main.id, neha.id, om.id, admin)
    detail = service.change_status(db, neha.id, A.DEACTIVATED, "Left the business", admin)
    assert detail.account_status is A.DEACTIVATED and detail.stores == []
    assert assignments(db, side.id) == [(om.name, True)]
    assert [h.to_status for h in detail.status_history][:1] == [A.DEACTIVATED]  # history kept, newest first
    again = service.change_status(db, neha.id, A.ACTIVE, "Rejoined", admin)
    assert again.account_status is A.ACTIVE


# ---------- access: only assigned stores, only while active ----------


def test_an_owner_reaches_only_assigned_stores(client, db, admin, owner, make_user, restaurant, make_item, store):
    item = make_item("Dal Makhani", "240.00", stock=10)
    other = make_user(Role.STORE_OWNER)
    h = login(client, other)
    urls = [
        f"/api/v1/restaurants/{restaurant.id}/menu/manage",
        f"/api/v1/restaurants/{restaurant.id}/performance",
        f"/api/v1/restaurants/{restaurant.id}/best-sellers",
    ]
    assert {client.get(u, headers=h).status_code for u in urls} == {403}
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/orders", headers=h).status_code == 404
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/sales", headers=h).status_code == 404
    assert client.post(f"/api/v1/menu/{item.id}/restock", json={"quantity": 1}, headers=h).status_code == 403
    assert (
        client.put(f"/api/v1/restaurants/{restaurant.id}/open", json={"is_open": False}, headers=h).status_code == 403
    )
    assert client.get("/api/v1/restaurants/mine", headers=h).json() == []

    service.assign(db, other.id, [restaurant.id], False, admin)  # now an additional manager
    assert {client.get(u, headers=h).status_code for u in urls} == {200}
    assert [r["name"] for r in client.get("/api/v1/restaurants/mine", headers=h).json()] == ["Sharma Dhaba"]

    service.remove(db, other.id, restaurant.id, admin)  # revoked on the very next request
    assert {client.get(u, headers=h).status_code for u in urls} == {403}


def test_a_suspended_owner_loses_all_access_at_once_and_is_told_why(client, db, admin, owner, restaurant):
    h = login(client, owner)
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/menu/manage", headers=h).status_code == 200
    service.change_status(db, owner.id, A.SUSPENDED, "Hygiene complaint under review", admin)
    r = client.get("/api/v1/restaurants/mine", headers=h)
    assert r.status_code == 403 and "suspended" in r.json()["detail"]
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/menu/manage", headers=h).status_code == 403
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/orders", headers=h).status_code == 404
    assert client.get("/api/v1/store-owner/me", headers=h).json()["account_status"] == "SUSPENDED"
    assert service.summary(db).stores_without_active_primary == 1  # the admin sees the store needs attention
    service.change_status(db, owner.id, A.ACTIVE, "Review closed", admin)
    assert client.get(f"/api/v1/restaurants/{restaurant.id}/menu/manage", headers=h).status_code == 200


def test_only_admins_manage_store_owners(client, db, owner, customer, restaurant):
    for who in (owner, customer):
        h = login(client, who)
        assert client.get("/api/v1/admin/store-owners", headers=h).status_code == 403
        r = client.post(
            f"/api/v1/admin/store-owners/{owner.id}/stores", json={"store_ids": [str(restaurant.id)]}, headers=h
        )
        assert r.status_code == 403  # no assigning yourself more stores
        assert client.post("/api/v1/restaurants", json={"name": "X", "address": "Y", "latitude": "30.7",
                                                        "longitude": "76.7"}, headers=h).status_code == 403  # fmt: skip
    assert client.get("/api/v1/store-owner/me", headers=login(client, customer)).status_code == 403


def test_every_active_manager_hears_about_new_orders(db, admin, owner, make_user, restaurant, make_item, customer):
    from app.modules.notifications.templates import messages_for
    from app.modules.outbox.model import OutboxEvent

    helper = make_user(Role.STORE_OWNER)
    service.assign(db, helper.id, [restaurant.id], False, admin)
    item = make_item("Dal Makhani", "240.00", stock=10)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    pay(db, order.id, "key-1", SimulatedOutcome.success, customer)
    paid = [
        e for e in db.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == order.id)).scalars()
        if e.payload.get("status") == "PAID"
    ]  # fmt: skip
    told = {
        m.user_id for m in messages_for(paid[0].event_type, paid[0].payload) if m.kind == "order.new_for_restaurant"
    }
    assert told == {str(owner.id), str(helper.id)}


# ---------- profile picture ----------


def test_pictures_are_checked_by_their_bytes_and_only_admins_or_self_see_them(client, admin, owner, make_user):
    ah, oh = login(client, admin), login(client, owner)
    url = f"/api/v1/admin/store-owners/{owner.id}/avatar"
    fake = client.put(
        url, files={"file": ("me.png", io.BytesIO(b"<script>alert(1)</script>"), "image/png")}, headers=ah
    )
    assert fake.status_code == 422
    big = client.put(url, files={"file": ("me.png", io.BytesIO(png() + b"\0" * 300_000), "image/png")}, headers=ah)
    assert big.status_code == 422
    assert client.put(url, files={"file": ("me.png", io.BytesIO(png()), "image/png")}, headers=ah).status_code == 204

    pic = f"/api/v1/store-owners/{owner.id}/avatar"
    r = client.get(pic, headers=oh)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    assert client.get(pic, headers=login(client, make_user(Role.STORE_OWNER))).status_code == 404
    assert client.get(f"/api/v1/admin/store-owners/{owner.id}", headers=ah).json()["has_avatar"] is True


# ---------- the directory and performance ----------


def test_the_directory_finds_owners_by_code_or_phone_and_counts_stores(db, admin, owner, restaurant, store):
    store("Unclaimed Kitchen")
    code = service.detail(db, owner.id).owner_code
    page = service.directory(db, q=code)
    assert [(r.user_id, r.stores, r.primary_stores) for r in page.items] == [(owner.id, 1, 1)]
    summary = service.summary(db)
    assert (summary.owners, summary.stores, summary.unassigned_stores) == (1, 2, 1)
    attention = service.store_page(db, attention_only=True)
    assert [s.name for s in attention.items] == ["Unclaimed Kitchen"]


def test_store_performance_counts_paid_orders_for_assigned_stores_only(
    db, admin, owner, restaurant, make_item, make_user, customer, rider
):
    item = make_item("Dal Makhani", "240.00", stock=10)
    done = place_order(db, order_payload(restaurant, (item, 2)), customer)
    pay(db, done.id, "key-1", SimulatedOutcome.success, customer)
    for status in (S.ACCEPTED, S.PREPARING, S.READY):
        change_status(db, done.id, status, owner)
    rider_steps(db, done.id, rider)
    unpaid = place_order(db, order_payload(restaurant, (item, 1)), customer)  # never seen by the store
    assert unpaid

    report = performance.for_store(db, restaurant.id, owner, 30)
    [s] = report.stores
    assert (s.orders, s.delivered, s.cancelled_or_rejected) == (1, 1, 0)
    assert s.food_sales == 480 + restaurant.packaging_charge and s.completion_rate == 1.0
    assert s.avg_prep_minutes is not None

    by_owner = performance.for_owner(db, owner.id, 30)
    assert [p.store_id for p in by_owner.stores] == [restaurant.id] and by_owner.stores[0].is_primary
    with pytest.raises(Forbidden):
        performance.for_store(db, restaurant.id, make_user(Role.STORE_OWNER), 30)


def test_the_check_itself_says_not_found_for_a_missing_store(db, owner):
    import uuid

    with pytest.raises(NotFound):
        ensure_can_manage(db, uuid.uuid4(), owner)
