"""The persistent cart: the database is the source of truth for logged-in customers.

Each test names the scenario it covers from the brief (numbers 1 to 15). Most
go over HTTP like the app does, so they check the auth and the JSON too.
"""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.core.exceptions import OutOfStock
from app.database.session import SessionLocal
from app.main import app
from app.modules.cart import service as cart_service
from app.modules.cart.model import Cart, CartItem
from app.modules.cart.schema import CartItemAdd
from app.modules.menu.model import MenuItem
from app.modules.orders.service import place_order
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role
from tests.conftest import SECTOR_17, SECTOR_22, TEST_PASSWORD
from tests.helpers import order_payload


def _login(client, email) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": email, "password": TEST_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _add(client, headers, item, quantity=1, **extra):
    return client.post(
        "/api/v1/cart/items", json={"menu_item_id": str(item.id), "quantity": quantity, **extra}, headers=headers
    )


def _cart(client, headers) -> dict:
    r = client.get("/api/v1/cart", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _line(cart: dict, item) -> dict:
    return next(line for line in cart["items"] if line["menu_item_id"] == str(item.id))


def _set(db, item, **values):
    db.execute(update(MenuItem).where(MenuItem.id == item.id).values(**values))
    db.commit()


@pytest.fixture
def other_restaurant(db, owner) -> Restaurant:
    r = Restaurant(
        owner_id=owner.id, name="Pal Dhaba", address="Sector 28", latitude=SECTOR_17[0], longitude=SECTOR_17[1]
    )
    db.add(r)
    db.commit()
    return r


# ---------- 1-3: add, change, remove ----------


def test_1_add_persists_in_postgresql(client, db, customer, make_item):
    paneer = make_item(price="150.00")
    h = _login(client, customer.email)
    r = _add(client, h, paneer, 2)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["item_count"] == 2 and body["subtotal"] == "300.00" and body["can_checkout"] is True
    assert _line(body, paneer)["status"] == "AVAILABLE"
    # In the database, not just in the response.
    line = db.execute(select(CartItem)).scalar_one()
    assert (line.menu_item_id, line.quantity, line.price_when_added) == (paneer.id, 2, Decimal("150.00"))

    # Adding the same dish again adds to the line; it never makes a second one.
    _add(client, h, paneer, 1)
    assert db.execute(select(func.count()).select_from(CartItem)).scalar_one() == 1
    assert _line(_cart(client, h), paneer)["quantity"] == 3


def test_2_update_quantity(client, customer, make_item):
    paneer = make_item(stock=10)
    h = _login(client, customer.email)
    line_id = _line(_add(client, h, paneer).json(), paneer)["id"]
    r = client.patch(f"/api/v1/cart/items/{line_id}", json={"quantity": 4}, headers=h)
    assert r.status_code == 200 and _line(r.json(), paneer)["quantity"] == 4
    v4 = r.json()["version"]
    r = client.patch(f"/api/v1/cart/items/{line_id}", json={"quantity": 1}, headers=h)
    assert _line(r.json(), paneer)["quantity"] == 1 and r.json()["version"] == v4 + 1  # every change bumps the version


@pytest.mark.parametrize("bad", [0, -1, 21, "two"])
def test_2b_quantity_must_be_1_to_20(client, customer, make_item, bad):
    paneer = make_item()
    h = _login(client, customer.email)
    line_id = _line(_add(client, h, paneer).json(), paneer)["id"]
    assert client.patch(f"/api/v1/cart/items/{line_id}", json={"quantity": bad}, headers=h).status_code == 422
    assert _add(client, h, paneer, bad).status_code == 422


def test_3_remove_and_clear(client, db, customer, make_item):
    paneer, naan = make_item("Paneer Tikka"), make_item("Butter Naan", price="40.00")
    h = _login(client, customer.email)
    _add(client, h, paneer)
    cart = _add(client, h, naan, 2).json()
    r = client.delete(f"/api/v1/cart/items/{_line(cart, paneer)['id']}", headers=h)
    assert [line["name"] for line in r.json()["items"]] == ["Butter Naan"]
    r = client.delete("/api/v1/cart", headers=h)
    assert r.json()["items"] == [] and r.json()["restaurant"] is None
    # Clearing empties the cart; the customer's cart row itself stays.
    assert db.execute(select(func.count()).select_from(CartItem)).scalar_one() == 0
    assert db.execute(select(func.count()).select_from(Cart)).scalar_one() == 1


# ---------- 4-6, 8: the cart outlives the page, the session, the device and the days ----------


def test_4_cart_survives_a_refresh(client, customer, make_item):
    paneer = make_item()
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)
    # A refresh is a new request with nothing in memory: the server answers from PostgreSQL.
    assert _line(TestClient(app).get("/api/v1/cart", headers=h).json(), paneer)["quantity"] == 2


def test_5_cart_survives_logout_and_login(client, customer, make_item):
    paneer = make_item()
    h = _login(client, customer.email)
    _add(client, h, paneer, 3)
    assert client.post("/api/v1/auth/logout", headers=h).status_code in (200, 204)
    assert client.get("/api/v1/cart", headers=h).status_code == 401  # the old token is revoked...
    h2 = _login(client, customer.email)
    assert _line(_cart(client, h2), paneer)["quantity"] == 3  # ...but the cart waited


def test_6_cart_follows_the_customer_to_another_device(customer, make_item):
    paneer = make_item()
    phone, laptop = TestClient(app), TestClient(app)  # two clients, two logins, two tokens
    hp, hl = _login(phone, customer.email), _login(laptop, customer.email)
    _add(phone, hp, paneer, 2)
    line = _line(_cart(laptop, hl), paneer)
    assert line["quantity"] == 2
    laptop.patch(f"/api/v1/cart/items/{line['id']}", json={"quantity": 5}, headers=hl)
    assert _line(_cart(phone, hp), paneer)["quantity"] == 5


def test_8_cart_is_still_there_two_days_later(client, db, customer, make_item):
    paneer = make_item(price="150.00")
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)
    # Two days pass: no expiry job, no TTL. The menu changed meanwhile.
    db.execute(update(CartItem).values(added_at=CartItem.added_at - timedelta(days=2)))
    db.commit()
    _set(db, paneer, price=Decimal("165.00"))
    cart = _cart(client, h)
    line = _line(cart, paneer)
    assert line["quantity"] == 2 and line["price_changed"] is True and cart["subtotal"] == "330.00"


# ---------- 7: guest cart merge ----------


def test_7_guest_cart_merges_into_the_saved_cart(client, db, customer, restaurant, make_item):
    paneer, naan, lassi = (
        make_item("Paneer Tikka"),
        make_item("Butter Naan"),
        make_item("Lassi", stock=None, track_stock=False),
    )
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)  # saved earlier, maybe on another device
    _add(client, h, lassi, 18)
    guest = {
        "restaurant_id": str(restaurant.id),
        "items": [
            {"menu_item_id": str(paneer.id), "quantity": 1},  # in both carts: 2 + 1
            {"menu_item_id": str(naan.id), "quantity": 2},  # only in the guest cart
            {"menu_item_id": str(lassi.id), "quantity": 5},  # 18 + 5 > 20: stops at 20
            {"menu_item_id": str(uuid.uuid4()), "quantity": 1},  # not a dish (any more)
        ],
    }
    r = client.post("/api/v1/cart/merge", json=guest, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    qty = {line["name"]: line["quantity"] for line in body["cart"]["items"]}
    assert qty == {"Paneer Tikka": 3, "Lassi": 20, "Butter Naan": 2}
    assert body["combined"] == ["Paneer Tikka", "Lassi"] and body["capped"] == ["Lassi"]
    assert body["skipped"] == ["A dish that's no longer on the menu"] and body["conflict"] is False


def test_7b_carts_from_two_restaurants_lose_neither_until_the_customer_chooses(
    client, customer, make_item, other_restaurant, db, owner
):
    paneer = make_item()
    dal = MenuItem(restaurant_id=other_restaurant.id, name="Dal Makhani", price=Decimal("240.00"), stock=10)
    db.add(dal)
    db.commit()
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)
    guest = {"restaurant_id": str(other_restaurant.id), "items": [{"menu_item_id": str(dal.id), "quantity": 1}]}

    asked = client.post("/api/v1/cart/merge", json=guest, headers=h).json()
    assert (
        asked["conflict"] is True
        and asked["saved_restaurant"] == "Sharma Dhaba"
        and asked["guest_restaurant"] == "Pal Dhaba"
    )
    assert [line["name"] for line in asked["cart"]["items"]] == ["Paneer Tikka"]  # nothing changed

    kept = client.post("/api/v1/cart/merge", json={**guest, "on_conflict": "keep_saved"}, headers=h).json()
    assert [line["name"] for line in kept["cart"]["items"]] == ["Paneer Tikka"]

    used = client.post("/api/v1/cart/merge", json={**guest, "on_conflict": "use_guest"}, headers=h).json()
    assert [line["name"] for line in used["cart"]["items"]] == ["Dal Makhani"]
    assert used["cart"]["restaurant"]["name"] == "Pal Dhaba"


def test_7c_guest_lines_are_validated_on_the_server(client, customer, restaurant, make_item, other_restaurant, db):
    paneer = make_item()
    dal = MenuItem(restaurant_id=other_restaurant.id, name="Dal Makhani", price=Decimal("240.00"), stock=10)
    db.add(dal)
    db.commit()
    h = _login(client, customer.email)
    # A tampered guest cart: a dish from another restaurant slipped in, a silly quantity.
    guest = {
        "restaurant_id": str(restaurant.id),
        "items": [{"menu_item_id": str(paneer.id), "quantity": 1}, {"menu_item_id": str(dal.id), "quantity": 1}],
    }
    body = client.post("/api/v1/cart/merge", json=guest, headers=h).json()
    assert [line["name"] for line in body["cart"]["items"]] == ["Paneer Tikka"]
    assert body["skipped"] == ["Dal Makhani (from a different restaurant than the rest)"]
    bad = {"restaurant_id": str(restaurant.id), "items": [{"menu_item_id": str(paneer.id), "quantity": 99}]}
    assert client.post("/api/v1/cart/merge", json=bad, headers=h).status_code == 422
    # Prices never come from the browser: a price field is simply ignored.
    priced = {
        "restaurant_id": str(restaurant.id),
        "items": [{"menu_item_id": str(paneer.id), "quantity": 1, "price": "1.00"}],
    }
    line = _line(client.post("/api/v1/cart/merge", json=priced, headers=h).json()["cart"], paneer)
    assert line["unit_price"] == "150.00" and line["line_total"] == "300.00"


# ---------- 9-11: what changed while the cart waited ----------


def test_9_sold_out_dish_stays_visible_and_blocks_checkout(client, db, customer, make_item):
    paneer, naan = make_item("Paneer Tikka", stock=5), make_item("Butter Naan", price="40.00")
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)
    _add(client, h, naan, 1)
    _set(db, paneer, consumed=5)  # other customers bought the rest
    cart = _cart(client, h)
    line = _line(cart, paneer)
    assert line["status"] == "OUT_OF_STOCK" and line["available"] == 0 and "Sold out" in line["message"]
    assert cart["can_checkout"] is False and cart["problems"][0].startswith("Paneer Tikka: Sold out")
    assert cart["subtotal"] == "40.00"  # only what can be ordered
    assert cart["item_count"] == 3  # but the badge still counts it: nothing vanished
    # The customer removes it, and can order the rest.
    after = client.delete(f"/api/v1/cart/items/{line['id']}", headers=h).json()
    assert after["can_checkout"] is True


def test_9b_switched_off_dish_and_closed_restaurant(client, db, customer, restaurant, make_item):
    paneer = make_item()
    h = _login(client, customer.email)
    _add(client, h, paneer)
    _set(db, paneer, is_available=False)
    assert _line(_cart(client, h), paneer)["status"] == "UNAVAILABLE"
    _set(db, paneer, is_available=True)
    restaurant.is_open = False
    db.commit()
    cart = _cart(client, h)
    assert cart["can_checkout"] is False and cart["problems"] == ["Sharma Dhaba isn't taking orders right now."]
    # And a dish that's sold out right now can't be added in the first place.
    _set(db, paneer, consumed=10)
    assert _add(client, h, paneer).status_code == 409


def test_10_price_change_is_shown_and_the_total_recalculated(client, db, customer, make_item):
    paneer = make_item(price="150.00")
    h = _login(client, customer.email)
    _add(client, h, paneer, 2)
    _set(db, paneer, price=Decimal("170.00"))
    cart = _cart(client, h)
    line = _line(cart, paneer)
    assert line["price_changed"] is True and line["price_when_added"] == "150.00" and line["unit_price"] == "170.00"
    assert "Price changed from Rs 150.00 to Rs 170.00" in line["message"]
    assert cart["subtotal"] == "340.00" and cart["can_checkout"] is True  # a new price informs; it doesn't block
    # Once the customer has seen it, the notice goes away.
    seen = client.post("/api/v1/cart/validate", json={"acknowledge_prices": True}, headers=h).json()
    assert _line(seen, paneer)["price_changed"] is False and _line(seen, paneer)["message"] is None


def test_11_fewer_left_than_requested(client, db, customer, make_item):
    paneer = make_item(stock=10)
    h = _login(client, customer.email)
    line_id = _line(_add(client, h, paneer, 5).json(), paneer)["id"]
    _set(db, paneer, consumed=8)  # 2 left
    line = _line(client.post("/api/v1/cart/validate", json={}, headers=h).json(), paneer)
    assert line["status"] == "LIMITED" and line["available"] == 2 and "Only 2 left" in line["message"]
    # Raising the quantity past the stock is refused; lowering it fixes the line.
    assert client.patch(f"/api/v1/cart/items/{line_id}", json={"quantity": 6}, headers=h).status_code == 409
    fixed = client.patch(f"/api/v1/cart/items/{line_id}", json={"quantity": 2}, headers=h).json()
    assert _line(fixed, paneer)["status"] == "AVAILABLE" and fixed["can_checkout"] is True


# ---------- 12, 15: the order is the only check that counts ----------


def test_12_a_sold_out_dish_cannot_be_ordered_even_from_a_valid_looking_cart(db, customer, restaurant, make_item):
    paneer = make_item(stock=3)
    cart_service.add_item(db, customer, CartItemAdd(menu_item_id=paneer.id, quantity=2))
    _set(db, paneer, consumed=3)
    with pytest.raises(OutOfStock):
        place_order(db, order_payload(restaurant, (paneer, 2)), customer)
    # The cart is untouched: nothing was ordered, nothing removed.
    assert db.execute(select(CartItem.quantity)).scalar_one() == 2


def test_15_order_creation_rechecks_stock_after_the_cart_said_yes(client, db, customer, restaurant, make_item):
    paneer, naan = make_item("Paneer Tikka", stock=5), make_item("Butter Naan", price="40.00")
    h = _login(client, customer.email)
    _add(client, h, paneer, 4)
    _add(client, h, naan, 2)
    assert client.post("/api/v1/cart/validate", json={}, headers=h).json()["can_checkout"] is True
    _set(db, paneer, consumed=2)  # between checkout and "Place order", 3 are left
    body = {
        "restaurant_id": str(restaurant.id),
        "delivery_address": "House 12, Sector 22",
        "delivery_location": SECTOR_22,
        "items": [{"menu_item_id": str(paneer.id), "quantity": 4}, {"menu_item_id": str(naan.id), "quantity": 2}],
    }
    r = client.post("/api/v1/orders", json=body, headers=h)
    assert r.status_code == 409 and "Only 3 left" in r.json()["detail"]
    assert db.execute(select(MenuItem.consumed).where(MenuItem.id == naan.id)).scalar_one() == 0  # all or nothing

    # With the quantity fixed, the order goes through, and those dishes leave the cart
    # in the same transaction.
    body["items"][0]["quantity"] = 3
    assert client.post("/api/v1/orders", json=body, headers=h).status_code == 201
    assert _cart(client, h)["items"] == []


def test_15b_ordering_part_of_the_cart_keeps_the_rest(db, customer, restaurant, make_item):
    paneer, naan = make_item("Paneer Tikka"), make_item("Butter Naan", price="40.00")
    cart_service.add_item(db, customer, CartItemAdd(menu_item_id=paneer.id, quantity=1))
    cart_service.add_item(db, customer, CartItemAdd(menu_item_id=naan.id, quantity=2))
    place_order(db, order_payload(restaurant, (paneer, 1)), customer)  # e.g. an API client ordering one dish
    view = cart_service.get_cart(SessionLocal(), customer)
    assert [line.name for line in view.items] == ["Butter Naan"]


# ---------- 13: concurrency ----------


def _in_threads(n, fn):
    barrier = threading.Barrier(n)

    def run(i):
        barrier.wait()  # all start at the same moment
        return fn(i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(run, range(n)))


def test_13_concurrent_adds_never_lose_an_update(customer, make_item, db):
    paneer = make_item(stock=None, track_stock=False)

    def add_one(_):
        session = SessionLocal()  # each thread is its own request with its own connection
        try:
            cart_service.add_item(session, customer, CartItemAdd(menu_item_id=paneer.id, quantity=1))
        finally:
            session.close()

    # 12 "+1" at once, starting with NO cart: one cart gets created, and every +1 counts.
    _in_threads(12, add_one)
    assert db.execute(select(func.count()).select_from(Cart)).scalar_one() == 1
    assert db.execute(select(CartItem.quantity)).scalar_one() == 12
    assert db.execute(select(Cart.version)).scalar_one() == 12


def test_13b_the_database_refuses_duplicates_even_without_the_service(db, customer, make_item):
    paneer = make_item()
    cart_service.add_item(db, customer, CartItemAdd(menu_item_id=paneer.id))
    cart_id = db.execute(select(Cart.id)).scalar_one()
    with pytest.raises(Exception, match="uq_cart_items_cart_menu_item"):
        db.execute(
            text(
                "INSERT INTO cart_items (id, cart_id, menu_item_id, quantity, price_when_added) VALUES (gen_random_uuid(), :c, :m, 1, 1)"
            ),
            {"c": cart_id, "m": paneer.id},
        )
    db.rollback()
    with pytest.raises(Exception, match="uq_carts_user_id"):
        db.execute(text("INSERT INTO carts (id, user_id) VALUES (gen_random_uuid(), :u)"), {"u": customer.id})
    db.rollback()
    with pytest.raises(Exception, match="quantity_in_range"):
        db.execute(update(CartItem).values(quantity=-3))
    db.rollback()


# ---------- 14: ownership ----------


def test_14_one_customer_cannot_touch_another_customers_cart(client, customer, make_user, make_item):
    paneer = make_item()
    mallory = make_user(Role.CUSTOMER)
    h_alice, h_mallory = _login(client, customer.email), _login(client, mallory.email)
    alice_line = _line(_add(client, h_alice, paneer, 2).json(), paneer)["id"]

    assert _cart(client, h_mallory)["items"] == []  # her own (empty) cart, not Alice's
    # Alice's line id, guessed or leaked, is "not found" for anyone else.
    assert client.patch(f"/api/v1/cart/items/{alice_line}", json={"quantity": 9}, headers=h_mallory).status_code == 404
    assert client.delete(f"/api/v1/cart/items/{alice_line}", headers=h_mallory).status_code == 404
    client.delete("/api/v1/cart", headers=h_mallory)  # clears HER cart only
    assert _line(_cart(client, h_alice), paneer)["quantity"] == 2


def test_14b_only_logged_in_customers_have_a_cart(client, owner, make_item):
    make_item()
    assert client.get("/api/v1/cart").status_code == 401
    assert client.get("/api/v1/cart", headers=_login(client, owner.email)).status_code == 403


def test_one_restaurant_per_cart(client, customer, make_item, other_restaurant, db):
    paneer = make_item()
    dal = MenuItem(restaurant_id=other_restaurant.id, name="Dal Makhani", price=Decimal("240.00"), stock=10)
    db.add(dal)
    db.commit()
    h = _login(client, customer.email)
    _add(client, h, paneer)
    r = _add(client, h, dal)
    assert r.status_code == 409 and r.json()["cart_restaurant_name"] == "Sharma Dhaba"
    r = _add(client, h, dal, replace_restaurant=True)
    assert [line["name"] for line in r.json()["items"]] == ["Dal Makhani"]


def test_reading_an_empty_cart_creates_nothing(client, db, customer):
    cart = _cart(client, _login(client, customer.email))
    assert cart["items"] == [] and cart["version"] == 0
    assert db.execute(select(func.count()).select_from(Cart)).scalar_one() == 0
