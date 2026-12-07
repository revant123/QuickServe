"""Phase 2: the Customer Ordering assistant.

The combo finder is plain code (exact totals, no LLM arithmetic); the tools
use the real search, menu, coupons, quote and cart. Covers the spec's
"product becoming unavailable during checkout" for the assistant's cart step.
"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.modules.ai import combos, provider
from app.modules.ai.model import AIApproval
from app.modules.cart import service as cart
from app.modules.menu.model import MenuItem
from app.modules.menu.schema import MenuItemCreate
from app.modules.menu.service import create_menu_item
from tests.ai_fake import ScriptedModel, call, say
from tests.helpers import NEAR
from tests.test_ai_order_support import login

PLACE = {"lat": NEAR.lat, "lng": NEAR.lng, "label": "Sector 22, Chandigarh"}


def D(id, name, price, veg=True, category="Main Course"):
    return combos.Dish(id, name, Decimal(price), veg, category)


# ---------- The combo finder (pure) ----------


def test_veg_for_two_within_budget_with_a_side_if_it_fits():
    shop = combos.Shop(
        "r1",
        "Sharma Dhaba",
        "25-30 min",
        (
            D("a", "Dal Tadka", "110"),
            D("b", "Paneer Butter Masala", "160"),
            D("c", "Butter Chicken", "180", veg=False),
            D("n", "Tandoori Roti", "15", category="Breads"),
            D("j", "Jeera Rice", "90", category="Rice & Biryani"),
        ),
    )
    found = combos.find([shop], people=2, budget=Decimal("250"), veg_only=True)
    best = found[0]
    # Two different mains don't fit (110 + 160 = 270), so: two veg portions plus a roti.
    assert sorted((d.name, q) for d, q in best.lines) == [("Dal Tadka", 1), ("Jeera Rice", 1), ("Tandoori Roti", 1)]
    assert best.food_total == Decimal("215") and best.has_side
    assert all(d.is_veg for c in found for d, _ in c.lines)
    assert all(c.food_total <= 250 for c in found)
    d = best.as_dict()
    assert d["food_total_rupees"] == "215" and d["left_in_budget_rupees"] == "35"


def test_nothing_fits_a_tiny_budget_and_cravings_are_respected():
    shop = combos.Shop(
        "r1", "X", "20-25 min", (D("a", "Thali", "200"), D("b", "Veg Biryani", "150", category="Rice & Biryani"))
    )
    assert combos.find([shop], people=2, budget=Decimal("100"), veg_only=False) == []
    found = combos.find([shop], people=1, budget=Decimal("500"), veg_only=False, craving="biryani")
    assert all(any("Biryani" in dish.name for dish, _ in c.lines) for c in found)


# ---------- Tools, end to end ----------


@pytest.fixture
def menu(db, restaurant, owner):
    def add(name, price, veg=True, category="Main Course", stock=20):
        return create_menu_item(
            db,
            restaurant.id,
            MenuItemCreate(name=name, price=Decimal(price), is_veg=veg, category=category, stock=stock),
            owner,
        )

    return {
        "dal": add("Dal Tadka", "110.00"),
        "rice": add("Jeera Rice", "90.00", category="Rice & Biryani"),
        "roti": add("Tandoori Roti", "15.00", category="Breads"),
        "chicken": add("Butter Chicken", "180.00", veg=False),
    }


def chat(client, headers, message, steps, place=PLACE, conversation_id=None):
    model = ScriptedModel(steps)
    body = {"message": message, "assistant": "customer_ordering"}
    if place:
        body["place"] = place
    if conversation_id:
        body["conversation_id"] = conversation_id
    with provider.use_model(model):
        r = client.post("/api/v1/ai/chat", json=body, headers=headers)
    return r, model


def test_veg_for_two_under_250_with_the_real_bill(client, db, customer, menu):
    r, model = chat(
        client,
        login(client, customer),
        "veg food for two under 250",
        [
            call("find_combos", people=2, budget_rupees=250, veg_only=True),
            say("Dal Tadka, Jeera Rice and a roti for ₹215."),
        ],
    )
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "answered"
    out = model.requests[1].last_output()["data"]
    best = out["combos"][0]
    assert best["restaurant"] == "Sharma Dhaba" and best["food_total_rupees"] == "215.00"
    assert {i["name"] for i in best["items"]} == {"Dal Tadka", "Jeera Rice", "Tandoori Roti"}
    assert all(i["veg"] for c in out["combos"] for i in c["items"])
    # The full bill comes from the same quote checkout uses: more than the food alone.
    assert Decimal(best["bill"]["total_rupees"]) > Decimal("215.00")
    assert "where" not in model.requests[0].system or "Sector 22" in model.requests[0].system


def test_an_ungrounded_price_in_the_answer_is_stopped(client, customer, menu):
    r, _ = chat(
        client,
        login(client, customer),
        "veg for two under 250",
        [call("find_combos", people=2, budget_rupees=250, veg_only=True), say("Get it all for just ₹199!")],
    )
    assert r.json()["outcome"] == "output_blocked"


def test_no_delivery_location_is_explained(client, customer, menu):
    r, model = chat(
        client,
        login(client, customer),
        "food?",
        [call("search_food", query="dal"), say("Please set your location.")],
        place=None,
    )
    assert model.requests[1].last_output()["error"] == "rejected"
    assert "Deliver to" in model.requests[1].last_output()["message"]


def test_search_only_returns_what_delivers_here(client, customer, menu):
    far = {"lat": 28.6139, "lng": 77.2090, "label": "Delhi"}  # 250 km away
    _, near_model = chat(client, login(client, customer), "dal", [call("search_food", query="dal"), say("ok")])
    assert [d["name"] for d in near_model.requests[1].last_output()["data"]["dishes"]] == ["Dal Tadka"]
    _, far_model = chat(
        client, login(client, customer), "dal", [call("search_food", query="dal"), say("ok")], place=far
    )
    assert far_model.requests[1].last_output()["data"]["dishes"] == []


def test_add_to_cart_after_the_customer_confirms(client, db, customer, menu):
    h = login(client, customer)
    r, _ = chat(client, h, "add 2 dal", [call("add_to_cart", menu_item_id=str(menu["dal"].id), quantity=2)])
    [pending] = r.json()["pending"]
    assert pending["summary"] == "Add 2 × Dal Tadka from Sharma Dhaba (₹110.00 each) to your cart?"
    assert cart.get_cart(db, customer).items == []  # nothing yet

    with provider.use_model(ScriptedModel([say("Added. Review your cart and check out when ready.")])):
        done = client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h)
    assert done.status_code == 200, done.text
    assert done.json()["actions"][0] == {"tool": "add_to_cart", "label": "Added to your cart", "status": "ok"}
    [line] = cart.get_cart(db, customer).items
    assert (line.name, line.quantity) == ("Dal Tadka", 2)


def test_declined_add_leaves_the_cart_empty(client, db, customer, menu):
    h = login(client, customer)
    r, _ = chat(client, h, "add dal", [call("add_to_cart", menu_item_id=str(menu["dal"].id), quantity=1)])
    with provider.use_model(ScriptedModel([say("No problem.")])):
        client.post(f"/api/v1/ai/confirmations/{r.json()['pending'][0]['id']}", json={"approve": False}, headers=h)
    assert cart.get_cart(db, customer).items == []


def test_a_dish_that_sells_out_before_confirming_is_not_added(client, db, customer, menu):
    h = login(client, customer)
    r, _ = chat(client, h, "add dal", [call("add_to_cart", menu_item_id=str(menu["dal"].id), quantity=2)])
    # Meanwhile the dish sells out.
    item = db.get(MenuItem, menu["dal"].id)
    item.consumed = item.stock
    db.commit()
    model = ScriptedModel([lambda seen: say("Sorry, " + seen.last_output()["message"])])
    with provider.use_model(model):
        done = client.post(
            f"/api/v1/ai/confirmations/{r.json()['pending'][0]['id']}", json={"approve": True}, headers=h
        )
    assert done.json()["actions"][0]["status"] == "rejected"
    assert cart.get_cart(db, customer).items == []
    db.expire_all()
    row = db.execute(select(AIApproval)).scalar_one()
    assert row.status == "FAILED" and row.result


def test_offers_are_only_real_coupons(client, customer, menu):
    _, model = chat(client, login(client, customer), "any offers?", [call("list_offers"), say("No offers right now.")])
    assert model.requests[1].last_output() == {"data": []}


def test_ordering_assistant_is_for_customers_only(client, make_user):
    from app.modules.users.model import Role

    for role in (Role.ADMIN, Role.STORE_OWNER, Role.RIDER):
        r, _ = chat(client, login(client, make_user(role)), "hi", [])
        assert r.status_code == 403


# ---------- Delivery time ("under 30 minutes") ----------


def test_the_shown_range_must_end_within_the_limit():
    from app.modules.ai.tools.customer_tools import shown_range_ends_by

    assert shown_range_ends_by(27, 30)  # the app shows "25-30 min": under 30
    assert not shown_range_ends_by(30, 30)  # "30-35 min" isn't under 30
    assert shown_range_ends_by(24, 25) and not shown_range_ends_by(26, 25)


@pytest.fixture
def slow_kitchen(db):
    from app.modules.restaurants.model import Restaurant

    slow = Restaurant(
        name="Slow Dum Biryani",
        address="Sector 17, Chandigarh",
        latitude=30.7410,
        longitude=76.7820,
        avg_prep_minutes=50,
        cuisines="Mughlai",
    )
    db.add(slow)
    db.commit()
    return slow


def test_under_n_minutes_lists_only_what_the_app_shows_within_it(client, db, customer, menu, slow_kitchen):
    from app.core.config import get_settings
    from app.modules.discovery import service as discovery
    from app.modules.discovery.schema import SortBy

    page = discovery.list_nearby(db, NEAR.lat, NEAR.lng, sort=SortBy.eta, settings=get_settings())
    fast, slow = page.restaurants[0], page.restaurants[-1]
    assert (fast.name, slow.name) == ("Sharma Dhaba", "Slow Dum Biryani")
    limit = fast.eta_minutes // 5 * 5 + 5  # where the fast one's shown range ends
    h = login(client, customer)

    r, model = chat(
        client,
        h,
        f"food delivered under {limit} minutes",
        [call("restaurants_near_me", within_minutes=limit, cuisine=None), say(f"Sharma Dhaba: {fast.eta_text}.")],
    )
    data = model.requests[1].last_output()["data"]
    assert [x["name"] for x in data["restaurants"]] == ["Sharma Dhaba"]
    assert data["fastest_overall"] is None and data["delivering_here"] == 2
    assert r.json()["outcome"] == "answered"

    r, model = chat(
        client,
        h,
        "anything in 10 minutes?",
        [call("restaurants_near_me", within_minutes=10, cuisine=None), say("Nothing that quick.")],
    )
    data = model.requests[1].last_output()["data"]
    assert data["restaurants"] == [] and data["fastest_overall"] == {
        "name": "Sharma Dhaba",
        "delivery_time": fast.eta_text,
    }


def test_a_delivery_time_the_tools_never_gave_is_stopped(client, customer, menu):
    h = login(client, customer)
    r, _ = chat(
        client,
        h,
        "how fast?",
        [call("restaurants_near_me", within_minutes=None, cuisine=None), say("Sharma Dhaba delivers in 12 minutes.")],
    )
    assert r.json()["outcome"] == "output_blocked"


def test_a_group_gets_the_share_per_person_worked_out(client, customer, menu):
    h = login(client, customer)
    r, model = chat(
        client,
        h,
        "food for four under 800",
        [
            call("find_combos", people=4, budget_rupees=800, veg_only=False, craving=None, restaurant_id=None),
            say("Here you go."),
        ],
    )
    data = model.requests[1].last_output()["data"]
    combo = data["combos"][0]
    food = Decimal(combo["food_total_rupees"])
    assert combo["food_per_person_rupees"] == str((food / 4).quantize(Decimal("1")))
    if combo.get("bill"):
        assert combo["bill"]["total_per_person_rupees"] == str(
            (Decimal(combo["bill"]["total_rupees"]) / 4).quantize(Decimal("1"))
        )


def test_a_rescued_handoff_can_still_be_confirmed(client, db, customer, menu):
    """The entry agent only announced the handoff; the service did it. The yes must
    still resume in the food assistant, through the general assistant."""
    h = login(client, customer)
    model = ScriptedModel(
        [
            say("Transferring you to the ordering specialist."),
            call("add_to_cart", menu_item_id=str(menu["dal"].id), quantity=1),
        ]
    )
    with provider.use_model(model):
        r = client.post(
            "/api/v1/ai/chat",
            json={"message": "add one dal tadka to my cart", "assistant": "general", "place": PLACE},
            headers=h,
        )
    [pending] = r.json()["pending"]
    with provider.use_model(ScriptedModel([say("Added.")])):
        done = client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h)
    assert done.status_code == 200, done.text
    [line] = cart.get_cart(db, customer).items
    assert (line.name, line.quantity) == ("Dal Tadka", 1)
    row = db.execute(select(AIApproval)).scalar_one()
    assert (row.status, row.requesting_agent) == ("EXECUTED", "customer_ordering")
