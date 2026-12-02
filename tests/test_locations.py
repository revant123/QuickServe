"""All-India pincodes, store locations and menu categories (locations/, menu categories, seed catalogue)."""

import csv
import gzip
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.modules.locations.model import Pincode
from app.modules.menu.categories import CATEGORIES
from app.modules.menu.model import MenuItem
from app.modules.menu.schema import MenuItemCreate
from app.modules.menu.service import create_menu_item, customer_menu
from app.modules.restaurants.model import Restaurant
from app.modules.stores.model import StoreManagerAssignment
from app.modules.users.model import Role, User
from scripts import seed_catalog
from scripts.build_pincodes import CHECKED
from tests.conftest import TEST_PASSWORD

DATA = Path(__file__).resolve().parents[1] / "migrations" / "data" / "india_pincodes.csv.gz"


def auth(client, user):
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---------- the reference table ----------


def test_the_migration_loads_every_state_and_union_territory(db):
    total, states, rough = db.execute(
        select(func.count(), func.count(func.distinct(Pincode.state)), func.count().filter(Pincode.approximate))
    ).one()
    assert total > 19_000 and states == 36
    assert rough < total * 0.2  # most pincodes have a real location
    # Every location is inside India's bounding box.
    lo_lat, hi_lat, lo_lng, hi_lng = db.execute(
        select(
            func.min(Pincode.latitude),
            func.max(Pincode.latitude),
            func.min(Pincode.longitude),
            func.max(Pincode.longitude),
        )
    ).one()
    assert (
        Decimal("6.5") <= lo_lat and hi_lat <= Decimal("37.5") and Decimal("68") <= lo_lng and hi_lng <= Decimal("97.5")
    )


def test_checked_localities_keep_their_hand_checked_coordinates(db):
    p = db.get(Pincode, "560034")
    assert (float(p.latitude), float(p.longitude)) == CHECKED["560034"] and not p.approximate
    assert db.get(Pincode, "999999") is None  # Army Postal Service codes are not delivery areas


def test_search_by_pincode_prefix_name_and_typo(client):
    def labels(q):
        r = client.get("/api/v1/locations/search", params={"q": q, "limit": 5})
        assert r.status_code == 200 and r.headers["cache-control"].startswith("public")
        return [p["label"] for p in r.json()]

    assert labels("560034") == ["Koramangala I Block, Bengaluru Urban 560034"]
    assert all(" 5600" in label for label in labels("5600"))
    assert labels("koramangala")[0].startswith("Koramangala")
    assert labels("koramangla")[0].startswith("Koramangala")  # a typo still finds it
    assert labels("Leh")[0] == "Leh, Leh Ladakh 194101"
    assert labels("port blair")[0].startswith("Port Blair")
    assert labels("zzzzqqq") == []


def test_pincode_lookup(client):
    r = client.get("/api/v1/locations/pincodes/682555")
    assert r.status_code == 200 and r.json()["state"] == "Lakshadweep"
    assert client.get("/api/v1/locations/pincodes/123").status_code == 422
    assert client.get("/api/v1/locations/pincodes/912345").status_code == 422  # 9xxxxx isn't a delivery pincode


def test_cities_lists_where_stores_are(client, db, restaurant):
    restaurant.city, restaurant.pincode = "Chandigarh", "160017"
    db.add(
        Restaurant(
            name="Leh Yak Café",
            address="Leh",
            city="Leh",
            pincode="194101",
            latitude=Decimal("34.16"),
            longitude=Decimal("77.58"),
        )
    )
    db.commit()
    cities = client.get("/api/v1/locations/cities").json()
    assert {(c["city"], c["state"], c["stores"]) for c in cities} == {
        ("Chandigarh", "Chandigarh", 1),
        ("Leh", "Ladakh", 1),
    }


def test_a_store_pincode_must_be_real(client, admin):
    body = {"name": "X", "address": "Somewhere", "latitude": "30.7", "longitude": "76.7", "cuisines": ["Punjabi"]}
    h = auth(client, admin)
    assert client.post("/api/v1/restaurants", json={**body, "pincode": "199999"}, headers=h).status_code == 422
    r = client.post("/api/v1/restaurants", json={**body, "city": "Leh", "pincode": "194101"}, headers=h)
    assert r.status_code == 201 and (r.json()["city"], r.json()["pincode"]) == ("Leh", "194101")


# ---------- menu categories ----------


def test_dishes_have_a_category_and_the_menu_is_grouped_by_it(db, owner, restaurant, client):
    for name, category in [
        ("Coffee", "Beverages"),
        ("Dosa", "Breakfast"),
        ("Thali", "Thalis & Combos"),
        ("Idli", "Breakfast"),
    ]:
        create_menu_item(
            db, restaurant.id, MenuItemCreate(name=name, price=Decimal("50"), category=category, stock=5), owner
        )
    assert [(i.category, i.name) for i in customer_menu(db, restaurant.id)] == [
        ("Breakfast", "Dosa"), ("Breakfast", "Idli"), ("Thalis & Combos", "Thali"), ("Beverages", "Coffee"),
    ]  # fmt: skip
    bad = client.post(
        f"/api/v1/restaurants/{restaurant.id}/menu",
        json={"name": "X", "price": "10.00", "category": "Snacks", "stock": 1},
        headers=auth(client, owner),
    )
    assert bad.status_code == 422  # not one of the fixed categories


def test_the_database_refuses_an_unknown_category(db, restaurant):
    db.add(MenuItem(restaurant_id=restaurant.id, name="X", price=Decimal("10"), category="Snacks", track_stock=False))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------- the seed catalogue ----------


def test_the_catalogue_covers_every_state_and_every_category():
    pins = {r["pincode"]: r for r in csv.DictReader(gzip.open(DATA, "rt", encoding="utf-8"))}
    states = {pins[s[2]]["state"] for s in seed_catalog.STORES}
    assert states | {"Chandigarh"} == {r["state"] for r in pins.values()}  # all 36
    used = Counter(d[4] for s in seed_catalog.STORES for m in s[6] for d in seed_catalog.MENUS[m])
    assert set(used) == set(CATEGORIES)
    assert all(s[2] in CHECKED for s in seed_catalog.STORES)  # every store sits on a checked location
    assert len({s[0] for s in seed_catalog.STORES}) == len(seed_catalog.STORES)


def test_catalogue_stores_get_a_primary_owner_and_the_demo_owner_as_additional(db, owner, monkeypatch):
    monkeypatch.setattr(seed_catalog, "STORES", seed_catalog.STORES[:2])
    assert seed_catalog.add_catalog(db, owner) == 2
    assert seed_catalog.add_catalog(db, owner) == 0  # safe to run again
    stores = list(db.execute(select(Restaurant).order_by(Restaurant.name)).scalars())
    assert [(s.city, s.pincode) for s in stores] == [("Delhi", "110006"), ("New Delhi", "110001")]
    for s in stores:
        rows = db.execute(
            select(StoreManagerAssignment.manager_id, StoreManagerAssignment.is_primary).where(
                StoreManagerAssignment.store_id == s.id
            )
        ).all()
        assert {(m == owner.id, p) for m, p in rows} == {(False, True), (True, False)}
        assert (
            db.execute(select(func.count()).select_from(MenuItem).where(MenuItem.restaurant_id == s.id)).scalar_one()
            >= 8
        )
    owners = db.execute(select(func.count()).select_from(User).where(User.role == Role.STORE_OWNER)).scalar_one()
    assert owners == len(seed_catalog.OWNERS) + 1
