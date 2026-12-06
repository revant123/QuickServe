"""The suggested questions people can tap (app/modules/ai/suggestions.py).

Every suggestion is sent through the real endpoint, agents, tools and
guardrails, with the offline demo in the model's place, and must reach the
tool (or the confirmation card) that answers it. If a suggestion stops
routing to the right place, a test here fails before anyone taps it.
"""

import pytest

from app.core.config import get_settings
from app.modules.ai import catalog
from app.modules.ai.suggestions import SUGGESTIONS, for_assistant
from app.modules.users.model import Role
from tests import test_ai_order_support
from tests.test_ai_order_support import login

paid_order = test_ai_order_support.paid_order
PLACE = {"lat": 30.7333, "lng": 76.7794, "label": "Sector 22, Chandigarh"}

# What answers each suggestion: a tool that ran, or the card it ends in.
ANSWERED_BY = {
    "Where is my latest order?": "diagnose_order",
    "Why is my order late?": "diagnose_order",
    "Show my recent orders": "list_my_recent_orders",
    "Can I still cancel my order?": "cancel_order",
    "I want a refund for my last order": "list_my_recent_orders",
    "Something was missing from my order": "list_my_recent_orders",
    "Veg food for two under ₹300": "find_combos",
    "What can I get in under 30 minutes?": "restaurants_near_me",
    "Find biryani near me": "search_food",
    "Something for four under ₹800": "find_combos",
    "Any offers today?": "list_offers",
    "How are my orders right now?": "orders_now",
    "How did my store do this week?": "store_performance",
    "How fast is my kitchen this week?": "prep_times",
    "What keeps selling out?": "sold_out_items",
    "Which dishes are switched off?": "menu_items",
    "What do customers complain about most?": "review_summary",
    "What's my rating this month?": "review_summary",
    "Pause orders for now": "pause_orders",
    "Start taking orders again": "set_store_open",
    "What needs attention right now?": "rider_exceptions",
    "Which riders are on a delivery?": "list_active_riders",
    "Any open rider alerts?": "rider_alerts",
    "What's waiting to go out?": "batching_preview",
    "Can the waiting orders go together?": "batching_preview",
    "How many riders are free right now?": "list_active_riders",
    "Which stores get the most complaints about cold food?": "stores_with_complaint",
    "Which stores have complaints about late delivery?": "stores_with_complaint",
    "What do customers say about riders?": "rider_review_summary",
    "What did I earn today?": "my_earnings",
    "How much did I earn this week?": "my_earnings",
    "How is my pay worked out?": "my_earnings",
    "Show my last few deliveries": "my_deliveries",
    "What should I do next?": "current_trip",
    "Do I have an offer waiting?": "current_trip",
    "Why am I not getting orders?": "why_no_offers",
    "What's my rating?": "my_status",
    "Am I showing as online?": "my_status",
}
ROLE_FIXTURE = {Role.CUSTOMER: "customer", Role.STORE_OWNER: "owner", Role.ADMIN: "admin", Role.RIDER: "rider"}
CASES = [
    pytest.param(assistant, role, q, id=f"{assistant}-{role.value}-{q[:30]}")
    for assistant, by_role in SUGGESTIONS.items()
    for role, groups in by_role.items()
    for g in groups
    for q in g.questions
]


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_offline_demo", True)


@pytest.mark.parametrize(("assistant", "role", "question"), CASES)
def test_every_suggestion_reaches_the_tool_that_answers_it(
    request, client, offline, restaurant, paid_order, assistant, role, question
):
    user = request.getfixturevalue(ROLE_FIXTURE[role])
    body = {"message": question, "assistant": assistant, "place": PLACE}
    if role is Role.STORE_OWNER:
        body["store_id"] = str(restaurant.id)  # the partner app always says which store
    r = client.post("/api/v1/ai/chat", json=body, headers=login(client, user))
    assert r.status_code == 200, r.text
    out = r.json()
    reached = {a["tool"] for a in out["actions"]} | {p["action"] for p in out["pending"]}
    assert ANSWERED_BY[question] in reached, (question, out["actions"], out["answer"][:200])
    assert out["outcome"] in ("answered", "needs_confirmation"), (question, out["outcome"], out["answer"][:200])
    for p in out["pending"]:  # leave nothing half-done
        client.post(f"/api/v1/ai/confirmations/{p['id']}", json={"approve": False}, headers=login(client, user))


def test_every_suggestion_has_an_expected_answer_and_fits_on_screen():
    seen = [q for by_role in SUGGESTIONS.values() for gs in by_role.values() for g in gs for q in g.questions]
    assert set(seen) == set(ANSWERED_BY)
    for by_role in SUGGESTIONS.values():
        for groups in by_role.values():
            assert all(1 <= len(g.questions) <= 6 for g in groups)
            questions = [q for g in groups for q in g.questions]
            assert len(questions) == len(set(questions))


def test_suggestions_only_for_assistants_the_role_may_use():
    for assistant, by_role in SUGGESTIONS.items():
        for role in by_role:
            assert role in catalog.ASSISTANTS[assistant].roles, (assistant, role)
    assert for_assistant("general", Role.RIDER) == ()


def test_status_sends_each_role_its_own_suggestions(client, customer, owner, admin, rider):
    def topics(user):
        status = client.get("/api/v1/ai/status", headers=login(client, user)).json()
        return {a["id"]: [g["topic"] for g in a["suggestions"]] for a in status["assistants"]}

    assert topics(customer)["general"] == ["Your orders", "Find food"]
    assert topics(customer)["customer_ordering"] == ["Find food"]
    assert topics(owner)["general"] == ["Today", "Kitchen and menu", "Reviews", "Quick changes (asks you first)"]
    assert topics(admin)["general"] == ["Right now", "Dispatch", "Stores and reviews"]
    assert topics(admin)["order_support"] == []  # admins look an order up by its id
    assert topics(rider) == {"rider_help": ["Right now", "Pay", "My account"]}  # and nothing else
