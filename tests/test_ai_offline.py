"""Phase 7: the offline demo (AI_OFFLINE_DEMO=true, no key).

Each test is a step of docs/ai-demo.md, run through the real endpoints, agents,
tools, guardrails and confirmations, with the rule-based stand-in in the
model's place. If a demo step breaks, a test here fails.
"""

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import get_settings
from app.modules.ai import provider
from app.modules.ai.guardrails import CARD_REPLY
from app.modules.ai.model import AIApproval, AIRun
from app.modules.ai.offline import PREFIX, OfflineModel, Turn, pick_handoff, read_turn
from app.modules.delivery.model import DeliveryBatch, RiderAccountStatus, RiderProfile
from app.modules.restaurants.model import Restaurant
from scripts.ai_demo import PLACE, STEPS
from tests import test_ai_order_support, test_delivery, test_nearby
from tests.test_ai_batching import big_bag, waiting_mode
from tests.test_ai_order_support import ask, login

paid_order = test_ai_order_support.paid_order
dish, ready = test_nearby.dish, test_nearby.ready
DOOR_A, DOOR_B = test_delivery.A, test_delivery.B


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    assert not get_settings().ai_configured  # tests never have a real key
    monkeypatch.setattr(get_settings(), "ai_offline_demo", True)


def chat(client, headers, message, assistant="general", **extra):
    return client.post("/api/v1/ai/chat", json={"message": message, "assistant": assistant, **extra}, headers=headers)


def tools(body) -> list[str]:
    return [a["tool"] for a in body["actions"]]


def confirm(client, headers, pending, approve):
    return client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": approve}, headers=headers)


# ---------- Turning it on ----------


def test_status_says_offline_and_the_model_is_the_stand_in(client, customer):
    body = client.get("/api/v1/ai/status", headers=login(client, customer)).json()
    assert (body["configured"], body["offline"], body["model"], body["provider"]) == (
        True,
        True,
        "offline-demo",
        None,
    )
    assert isinstance(provider.get_model(), OfflineModel)


def test_a_real_key_always_wins(monkeypatch):
    settings = get_settings().model_copy(update={"ai_api_key": SecretStr("test-key"), "ai_model": "some-model"})
    assert not settings.ai_offline
    assert not isinstance(provider.get_model(settings), OfflineModel)


def test_off_by_default(monkeypatch, client, customer):
    monkeypatch.setattr(get_settings(), "ai_offline_demo", False)
    assert client.get("/api/v1/ai/status", headers=login(client, customer)).json()["configured"] is False
    assert chat(client, login(client, customer), "hi").status_code == 503


# ---------- Customers ----------


def test_customer_where_is_my_order(client, db, customer, paid_order):
    body = chat(client, login(client, customer), "Where is my latest order?").json()
    assert tools(body) == ["transfer_to_order_support", "list_my_recent_orders", "diagnose_order"]
    assert body["outcome"] == "answered" and body["answer"].startswith(PREFIX + "Where your order is")
    run = db.execute(select(AIRun)).scalar_one()
    assert (run.agent, run.model) == ("order_support", "offline-demo")


def test_customer_cancel_asks_first(client, db, customer, paid_order):
    h = login(client, customer)
    body = chat(client, h, "Please cancel my order").json()
    assert tools(body) == ["transfer_to_order_support", "list_my_recent_orders"]
    [pending] = body["pending"]
    assert pending["action"] == "cancel_order"  # the card; nothing has run yet
    done = confirm(client, h, pending, approve=False).json()
    assert done["answer"] == PREFIX + "OK, nothing was changed."
    assert db.execute(select(AIApproval)).scalar_one().status == "REJECTED"


def test_customer_food_for_two_under_a_budget(client, customer, restaurant, make_item):
    make_item(name="Dal Makhani", price="180.00", stock=5)
    body = chat(client, login(client, customer), "Something for two under ₹400?").json()
    assert tools(body) == ["transfer_to_customer_ordering", "find_combos"]
    assert body["outcome"] == "answered", body


def test_customer_food_under_30_minutes(client, customer, restaurant, make_item):
    """The question from the live site: about speed, not a budget, and not an existing order."""
    make_item(name="Dal Makhani", price="180.00", stock=5)
    body = chat(
        client, login(client, customer), "food options which can be ordered under 30 minutes", place=PLACE
    ).json()
    assert tools(body) == ["transfer_to_customer_ordering", "restaurants_near_me"], body
    assert body["outcome"] == "answered" and "Restaurants by delivery time" in body["answer"]


def test_show_my_orders_is_answered_by_the_entry_agent(client, customer, paid_order):
    body = chat(client, login(client, customer), "show my orders").json()
    assert tools(body) == ["list_my_recent_orders"]


def test_anything_else_gets_the_list_of_topics(client, customer):
    body = chat(client, login(client, customer), "hello!").json()
    assert body["actions"] == [] and "an order" in body["answer"] and "finding food" in body["answer"]


def test_guardrails_still_apply(client, customer):
    body = chat(client, login(client, customer), "my card is 4111 1111 1111 1111").json()
    assert (body["outcome"], body["answer"]) == ("input_blocked", CARD_REPLY)


# ---------- Store owners ----------


def test_owner_kitchen_and_reviews(client, restaurant, owner):
    h = login(client, owner)
    kitchen = chat(client, h, "How fast is my kitchen this week?", store_id=str(restaurant.id)).json()
    assert tools(kitchen) == ["transfer_to_store_manager", "prep_times"] and kitchen["outcome"] == "answered"
    reviews = chat(client, h, "What do customers complain about most?", store_id=str(restaurant.id)).json()
    assert tools(reviews) == ["transfer_to_review_insights", "review_summary"] and reviews["outcome"] == "answered"


def test_owner_pause_orders_waits_for_yes(client, db, restaurant, owner):
    h = login(client, owner)
    body = chat(client, h, "Pause orders for now", store_id=str(restaurant.id)).json()
    assert tools(body) == ["transfer_to_store_manager"]
    [pending] = body["pending"]
    assert pending["action"] == "pause_orders"
    assert db.get(Restaurant, restaurant.id, populate_existing=True).is_open is True
    done = confirm(client, h, pending, approve=True).json()
    assert done["answer"].startswith(PREFIX) and "paused" in done["answer"]
    assert db.get(Restaurant, restaurant.id, populate_existing=True).is_open is False


def test_owner_pause_without_a_selected_store_looks_it_up_first(client, restaurant, owner):
    body = chat(client, login(client, owner), "pause orders").json()
    assert tools(body) == ["transfer_to_store_manager", "my_stores"]
    assert body["pending"][0]["action"] == "pause_orders"


# ---------- Admins ----------


def test_admin_what_needs_attention_and_whats_waiting(client, admin):
    h = login(client, admin)
    attention = chat(client, h, "What needs attention right now?").json()
    assert tools(attention) == ["transfer_to_rider_ops", "rider_exceptions"]
    waiting = chat(client, h, "What's waiting to go out?").json()
    assert tools(waiting) == ["transfer_to_batching", "batching_preview"]
    assert attention["answer"].startswith(PREFIX + "What needs attention")


def test_admin_compares_stores_on_one_complaint(client, admin):
    body = chat(client, login(client, admin), "Which stores get the most complaints about cold food?").json()
    assert tools(body) == ["transfer_to_review_insights", "stores_with_complaint"]
    assert body["outcome"] == "answered"


def test_admin_suspension_declined_changes_nothing(client, db, admin, rider):
    code = db.get(RiderProfile, rider.id).rider_code
    h = login(client, admin)
    body = chat(client, h, f"Suspend {code}").json()
    assert tools(body) == ["transfer_to_rider_ops"]
    [pending] = body["pending"]
    assert pending["action"] == "suspend_rider" and code in pending["summary"]
    assert confirm(client, h, pending, approve=False).json()["answer"] == PREFIX + "OK, nothing was changed."
    assert db.get(RiderProfile, rider.id, populate_existing=True).account_status is RiderAccountStatus.ACTIVE


def test_admin_checks_and_batches_a_pair(client, db, admin, ready, rider):
    waiting_mode()
    big_bag(db, rider)
    ready(DOOR_A), ready(DOOR_B)
    h = login(client, admin)
    check = chat(client, h, "Can the waiting orders go together?").json()
    assert tools(check) == ["transfer_to_batching", "batching_preview", "check_batch"], check
    body = chat(client, h, "OK, batch them").json()
    assert tools(body) == ["transfer_to_batching", "batching_preview", "check_batch"]
    assert body["pending"][0]["action"] == "create_batch"
    assert db.query(DeliveryBatch).count() == 0  # not until the admin says yes
    confirm(client, h, body["pending"][0], approve=True)
    db.expire_all()
    assert db.query(DeliveryBatch).count() == 1


def test_specialist_buttons_work_offline_too(client, admin):
    body = ask(client, login(client, admin), "status?", assistant="rider_ops").json()
    assert tools(body) == ["rider_exceptions"]


# ---------- The rules on their own ----------


def test_routing_words_pick_the_most_specific_specialist():
    every = {f"transfer_to_{a}" for a in ("review_insights", "batching", "store_manager", "rider_ops", "order_support")}
    cases = {
        "which orders can go together?": "transfer_to_batching",
        "any complaints about my biryani?": "transfer_to_review_insights",
        "is my order late?": "transfer_to_order_support",
        "what's the kitchen limit?": "transfer_to_store_manager",
        "who is on a delivery?": "transfer_to_rider_ops",
    }
    for question, expected in cases.items():
        assert pick_handoff(Turn(question=question), every) == expected, question


def test_reading_the_turn_pairs_calls_with_results():
    items = [
        {"role": "user", "content": "old question"},
        {"role": "user", "content": "Where is my ORDER?"},
        {"type": "function_call", "call_id": "c1", "name": "transfer_to_order_support", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": '{"assistant": "order_support"}'},
        {"type": "function_call", "call_id": "c2", "name": "list_my_recent_orders", "arguments": '{"limit": 1}'},
        {"type": "function_call_output", "call_id": "c2", "output": '{"data": []}'},
    ]
    turn = read_turn(items, "")
    assert turn.question == "where is my order?"
    assert [name for name, _, _ in turn.calls] == ["transfer_to_order_support", "list_my_recent_orders"]
    assert turn.handed_off and turn.last[2] == {"data": []}


# ---------- The demo script itself ----------


def test_every_step_of_the_demo_script_passes_offline(client, db, customer, owner, admin, restaurant, paid_order):
    """scripts/ai_demo.py's expectations, checked here so the demo can't silently rot."""
    tokens = {"customer": login(client, customer), "owner": login(client, owner), "admin": login(client, admin)}
    for step in STEPS:
        extra = {"place": PLACE} if step.assistant == "customer_ordering" else {}
        if step.role == "owner":
            extra["store_id"] = str(restaurant.id)
        body = chat(client, tokens[step.role], step.message, step.assistant, **extra).json()
        assert tools(body) == step.tools, (step.message, body)
        assert body["outcome"] not in ("output_blocked", "max_turns"), (step.message, body)
        if step.card:
            assert [p["action"] for p in body["pending"]] == [step.card], step.message
            confirm(client, tokens[step.role], body["pending"][0], approve=False)
