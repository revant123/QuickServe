"""Phase 4: store insights, review labels, and the store assistants.

The phase's "done when": store isolation, and exact counts and percentages.
Times are set by moving rows into the past (the reports read the database
clock), as test_tracking.py does.
"""

import asyncio
import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import pytest
from agents.tool_context import ToolContext
from pydantic import SecretStr
from sqlalchemy import select, text

from app.core.config import get_settings
from app.database.session import transaction
from app.modules.ai import provider
from app.modules.ai.context import AIContext, Approved
from app.modules.ai.guardrails import ungrounded_percents
from app.modules.ai.model import AIApproval
from app.modules.ai.tools.store_tools import set_store_open
from app.modules.menu.model import InventoryCycle, MenuItem
from app.modules.menu.repository import db_now
from app.modules.notifications.templates import messages_for
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.model import OrderStatusEvent
from app.modules.orders.service import change_status, place_order
from app.modules.outbox.model import OutboxEvent
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.restaurants.model import Restaurant
from app.modules.reviews import labelling, labels
from app.modules.reviews.model import Review, ReviewIssueNotice, ReviewLabel
from app.modules.stores import insights
from app.modules.stores.model import OwnerAccountStatus, StoreOwnerProfile
from app.modules.stores.service import give_store
from app.modules.users.model import Role
from tests.ai_fake import ScriptedModel, call, say
from tests.helpers import order_payload
from tests.test_ai_order_support import login

IST = ZoneInfo("Asia/Kolkata")


def fresh(db, model, key):
    return db.get(model, key, populate_existing=True)


def rows(db, model, *where):
    db.expire_all()
    return list(db.execute(select(model).where(*where)).scalars())


def sql(db, statement, **params):
    db.execute(text(statement), params)
    db.commit()


def confirm(client, headers, approval_id, approve=True):
    return client.post(f"/api/v1/ai/confirmations/{approval_id}", json={"approve": approve}, headers=headers)


def chat(client, headers, message, assistant="store_manager", store_id=None):
    body = {"message": message, "assistant": assistant}
    if store_id:
        body["store_id"] = str(store_id)
    return client.post("/api/v1/ai/chat", json=body, headers=headers)


@pytest.fixture
def other_store(db, make_user):
    """Pind Balluchi, managed by a different owner."""
    other_owner = make_user(Role.STORE_OWNER)
    r = Restaurant(name="Pind Balluchi", address="Sector 35, Chandigarh", latitude=30.7230, longitude=76.7600)
    db.add(r)
    db.commit()
    with transaction(db):
        give_store(db, other_owner, r)
    return r, other_owner


@pytest.fixture
def cook(db, restaurant, owner, make_item, make_user):
    """cook(minutes, accepted_at, dishes): an order the kitchen accepted at
    `accepted_at` and marked READY `minutes` later."""
    menu = {}

    def _cook(minutes: float, accepted_at, dishes=("Dal Makhani",)):
        lines = []
        for name in dishes:
            if name not in menu:
                menu[name] = make_item(name=name, price="200.00", stock=None, track_stock=False)
            lines.append((menu[name], 1))
        who = make_user()
        order = place_order(db, order_payload(restaurant, *lines), who)
        pay(db, order.id, f"pay-{order.id}", SimulatedOutcome.success, who)
        for status in (S.ACCEPTED, S.PREPARING, S.READY):
            change_status(db, order.id, status, owner)
        with transaction(db):
            for status, at in ((S.ACCEPTED, accepted_at), (S.READY, accepted_at + timedelta(minutes=minutes))):
                db.execute(
                    OrderStatusEvent.__table__.update()
                    .where(OrderStatusEvent.order_id == order.id, OrderStatusEvent.to_status == status)
                    .values(created_at=at)
                )
        return order

    return _cook


@pytest.fixture
def review(db, restaurant, make_item, make_user):
    """review(stars, comment, days_ago, store): a review on a real (placed) order."""
    dish = {}

    def _review(stars: int, comment: str = "", days_ago: float = 1, store=None):
        store = store or restaurant
        if store.id not in dish:
            item = MenuItem(restaurant_id=store.id, name="Thali", price=150, stock=None, track_stock=False)
            db.add(item)
            db.commit()
            dish[store.id] = item
        who = make_user()
        order = place_order(db, order_payload(store, (dish[store.id], 1)), who)
        with transaction(db):
            r = Review(
                order_id=order.id,
                restaurant_id=store.id,
                customer_id=who.id,
                rating=stars,
                comment=comment,
                created_at=db_now(db) - timedelta(days=days_ago),
            )
            db.add(r)
        return r

    return _review


# ---------- Preparation times: exact numbers ----------


def test_prep_times_median_tail_promise_hours_and_dishes(db, restaurant, cook):
    two_days_ago = db_now(db).astimezone(IST) - timedelta(days=2)
    lunch = two_days_ago.replace(hour=13, minute=10, second=0, microsecond=0)
    dinner = two_days_ago.replace(hour=20, minute=15, second=0, microsecond=0)
    cook(10, lunch, ("Dal Makhani", "Naan"))
    cook(20, lunch + timedelta(minutes=30), ("Dal Makhani",))
    cook(30, dinner, ("Dal Makhani",))
    cook(45, dinner - timedelta(days=9), ("Dal Makhani",))  # 11 days ago: outside a 7-day window

    since, until = insights.period(db_now(db), 7)
    report = insights.prep(db, fresh(db, Restaurant, restaurant.id), since, until)
    assert report.orders_measured == 3
    assert report.promised_minutes == 20  # the store's setting (the default)
    assert (report.median_minutes, report.p90_minutes) == (20.0, 28.0)  # percentile_cont over 10, 20, 30
    assert (report.over_promise, report.over_promise_percent) == (1, 33.3)  # only the 30-minute one
    assert [(h.hour, h.orders, h.median_minutes) for h in report.by_hour] == [(13, 2, 15.0), (20, 1, 30.0)]
    # Dal Makhani was in all three; Naan in one (under the 3-order minimum).
    assert [(d.name, d.orders, d.median_minutes) for d in report.slowest_dishes] == [("Dal Makhani", 3, 20.0)]

    month = insights.prep(db, restaurant, *insights.period(db_now(db), 30))
    assert (month.orders_measured, month.median_minutes) == (4, 25.0)


def test_an_order_with_events_out_of_order_is_left_out(db, restaurant, cook):
    cook(-5, db_now(db) - timedelta(hours=2))  # READY recorded before ACCEPTED
    cook(12, db_now(db) - timedelta(hours=1))
    report = insights.prep(db, restaurant, *insights.period(db_now(db), 7))
    assert (report.orders_measured, report.median_minutes) == (1, 12.0)


def test_prep_times_with_no_orders_say_none_not_zero(db, restaurant):
    report = insights.prep(db, restaurant, *insights.period(db_now(db), 7))
    assert (report.orders_measured, report.median_minutes, report.over_promise_percent) == (0, None, None)


# ---------- Sold out ----------


def test_sold_out_counts_each_cycle_and_how_soon_it_ran_out(db, restaurant, make_item):
    item = make_item(name="Chole Bhature", stock=20)
    now = db_now(db)
    with transaction(db):
        db.execute(
            InventoryCycle.__table__.update()
            .where(InventoryCycle.menu_item_id == item.id, InventoryCycle.cycle_no == 1)
            .values(started_at=now - timedelta(days=3), sold_out_at=now - timedelta(days=3, hours=-2),
                    closed_at=now - timedelta(days=2))
        )  # fmt: skip
        db.add(InventoryCycle(menu_item_id=item.id, cycle_no=2, started_at=now - timedelta(days=2),
                              sold_out_at=now - timedelta(days=2, hours=-4), closed_at=now - timedelta(hours=5),
                              units_stocked=20))  # fmt: skip
        db.add(InventoryCycle(menu_item_id=item.id, cycle_no=3, started_at=now - timedelta(hours=5), units_stocked=20))
        db.execute(
            MenuItem.__table__.update().where(MenuItem.id == item.id)
            .values(cycle_no=3, sold_out_at=now - timedelta(hours=1))
        )  # fmt: skip
    make_item(name="Lassi", stock=50)  # never sold out: not listed

    report = insights.sold_out(db, restaurant, *insights.period(db_now(db), 7))
    [row] = report.items
    assert (row.name, row.times_sold_out, row.restocks, row.median_minutes_to_sell_out, row.sold_out_now) == (
        "Chole Bhature",
        3,
        3,
        240,  # median of 120, 240, 240
        True,
    )
    assert report.sold_out_now == 1


# ---------- Review labels: keywords, exact counts and percentages ----------


def test_reviews_are_labelled_once_and_counted_exactly(db, restaurant, review):
    review(2, "Food arrived cold and the dal was bland")
    review(1, "Totally cold, also late by an hour")
    review(2, "Packaging leaked everywhere")
    review(5, "Delicious, still hot")
    review(4, "")  # stars only: labelled, but not in the percentages
    review(1, "Cold again", days_ago=20)  # the period before (for a 14-day window)

    done = labelling.run(db)
    assert (done.stars, done.keywords, done.model) == (1, 5, 0)
    assert labelling.run(db).keywords == 0  # each review is labelled once

    s = labels.summary(db, restaurant.id, 14, db_now(db))
    assert (s.reviews, s.with_comment, s.labelled_with_comment, s.waiting_for_label) == (5, 4, 4, 0)
    assert s.sentiment == {"POSITIVE": 1, "NEUTRAL": 0, "NEGATIVE": 3}
    by = {c.category: c for c in s.categories}
    cold = by["TEMPERATURE"]
    assert (cold.mentions, cold.negative, cold.negative_percent, cold.negative_previous) == (2, 2, 50.0, 1)
    assert cold.quotes == ["Totally cold, also late by an hour", "Food arrived cold and the dal was bland"]
    assert (by["PACKAGING"].negative, by["PACKAGING"].negative_percent) == (1, 25.0)
    assert (by["TASTE"].mentions, by["TASTE"].negative, by["TASTE"].positive) == (2, 1, 1)  # bland; delicious
    assert s.categories[0].category == "TEMPERATURE"  # most negative first


def test_quotes_mask_personal_details():
    assert labels.excerpt("Call me on +91 98765 43210 or a.b@example.com, food was cold") == (
        "Call me on [number] or [email] food was cold"
    )


class FakeLabeller(BaseHTTPRequestHandler):
    calls: list[dict] = []
    reply: object = None

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLabeller.calls.append(body)
        if FakeLabeller.reply == "fail":
            self.send_response(500)
            self.end_headers()
            return
        data = json.dumps(
            {"choices": [{"index": 0, "message": {"role": "assistant", "content": FakeLabeller.reply}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def labeller_api(monkeypatch):
    FakeLabeller.calls, FakeLabeller.reply = [], None
    server = HTTPServer(("127.0.0.1", 0), FakeLabeller)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s = get_settings()
    monkeypatch.setattr(s, "ai_api_key", SecretStr("test-key-not-real"))
    monkeypatch.setattr(s, "ai_base_url", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(s, "ai_model", "fake-flash")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield s
    server.shutdown()


def test_the_model_labels_a_batch_and_bad_answers_fall_back(db, restaurant, review, labeller_api):
    a = review(2, "The paneer was swimming in oil")  # the model knows this is TASTE; keywords know "oily" not "oil"
    b = review(3, "ok")
    FakeLabeller.reply = (
        "Here you go:\n```json\n"
        + json.dumps(
            {
                "labels": [
                    {"id": 1, "topics": ["TASTE"], "sentiment": "NEGATIVE"},
                    {"id": 2, "topics": ["ROCKETS"], "sentiment": "NEUTRAL"},  # unknown topic: ignored
                ]
            }
        )
        + "\n```"
    )
    done = labelling.run(db)
    assert (done.model, done.keywords) == (1, 1)
    la, lb = fresh(db, ReviewLabel, a.id), fresh(db, ReviewLabel, b.id)
    assert (la.categories, la.sentiment, la.labeller) == (["TASTE"], "NEGATIVE", "llm:fake-flash")
    assert (lb.categories, lb.labeller) == ([], labels.KEYWORDS_LABELLER)
    [sent] = FakeLabeller.calls
    user = json.loads(sent["messages"][1]["content"])
    assert user == [
        {"id": 1, "stars": 2, "text": "The paneer was swimming in oil"},
        {"id": 2, "stars": 3, "text": "ok"},
    ]
    assert str(a.id) not in json.dumps(sent)  # no ids or names leave QuickServe

    # Within the interval: no second request, however many new reviews.
    review(1, "cold")
    labelling.run(db)
    assert len(FakeLabeller.calls) == 1


def test_a_model_outage_never_blocks_labels(db, restaurant, review, labeller_api):
    r = review(1, "Cold and late")
    FakeLabeller.reply = "fail"
    labelling.run(db)
    label = fresh(db, ReviewLabel, r.id)
    assert (label.categories, label.labeller) == (["LATE", "TEMPERATURE"], labels.KEYWORDS_LABELLER)


def test_the_daily_budget_caps_model_requests(db, restaurant, review, labeller_api, monkeypatch):
    monkeypatch.setattr(labeller_api, "ai_label_batches_per_day", 1)
    monkeypatch.setattr(labeller_api, "ai_label_interval_minutes", 0)
    FakeLabeller.reply = json.dumps({"labels": [{"id": 1, "topics": [], "sentiment": "POSITIVE"}]})
    review(5, "Lovely")
    labelling.run(db)
    from app.core.redis import get_redis

    get_redis().delete("ai:labels:next")
    review(5, "Lovely again")
    labelling.run(db)
    assert len(FakeLabeller.calls) == 1  # the second batch waited for tomorrow (keywords meanwhile)


# ---------- Recurring complaints ----------


def test_a_recurring_complaint_notifies_the_store_once(db, restaurant, owner, review):
    for comment in ("cold food", "cold again", "stone cold"):
        review(2, comment)
    review(1, "cold", days_ago=9)  # outside the 7-day window
    labelling.run(db)
    [notice] = rows(db, ReviewIssueNotice)
    assert (notice.restaurant_id, notice.category, notice.reviews, notice.window_days) == (
        restaurant.id,
        "TEMPERATURE",
        3,
        7,
    )
    [event] = rows(db, OutboxEvent, OutboxEvent.event_type == "reviews.recurring_issue")
    assert event.payload["manager_ids"] == [str(owner.id)]
    [msg] = messages_for(event.event_type, event.payload)
    assert (msg.user_id, msg.title) == (str(owner.id), "3 recent reviews mention food arriving cold")

    review(1, "freezing cold")
    labelling.run(db)
    assert len(rows(db, ReviewIssueNotice)) == 1  # not again within the window


# ---------- The Insights endpoint: store isolation ----------


def test_insights_are_for_the_stores_own_managers_and_admins(
    client, db, restaurant, owner, admin, customer, other_store
):
    store_b, owner_b = other_store
    r = client.get(f"/api/v1/ai/insights/store/{restaurant.id}?days=14", headers=login(client, owner))
    assert r.status_code == 200, r.text
    assert (r.json()["store"], r.json()["days"]) == ("Sharma Dhaba", 14)
    assert client.get(f"/api/v1/ai/insights/store/{restaurant.id}", headers=login(client, admin)).status_code == 200
    for someone in (owner_b, customer):
        h = login(client, someone)
        assert client.get(f"/api/v1/ai/insights/store/{restaurant.id}", headers=h).status_code == 403
    assert (
        client.get(f"/api/v1/ai/insights/store/{restaurant.id}?days=9", headers=login(client, owner)).status_code == 422
    )


# ---------- Store Manager assistant ----------


def test_owner_asks_how_fast_the_kitchen_is(client, db, restaurant, owner, cook):
    cook(25, db_now(db) - timedelta(hours=3))
    model = ScriptedModel(
        [
            call("prep_times"),  # no store given: the owner's only store
            lambda seen: say(
                f"Median {seen.last_output()['data']['median_minutes']} min against a promise of "
                f"{seen.last_output()['data']['promised_minutes']} min; "
                f"{seen.last_output()['data']['over_promise_percent']}% of orders ran over."
            ),
        ]
    )
    with provider.use_model(model):
        body = chat(client, login(client, owner), "How fast is my kitchen?").json()
    assert body["outcome"] == "answered", body
    assert body["answer"] == "Median 25.0 min against a promise of 20 min; 100.0% of orders ran over."


def test_another_owners_store_looks_missing_to_every_tool(client, db, restaurant, other_store):
    _, owner_b = other_store
    model = ScriptedModel(
        [
            call("prep_times", store=str(restaurant.id)),
            call("review_summary", store="Sharma Dhaba"),
            call("set_store_open", store=str(restaurant.id), open=False),
            say("I can't find that store."),
        ]
    )
    with provider.use_model(model):
        body = chat(client, login(client, owner_b), "how is Sharma Dhaba doing?").json()
    assert [a["status"] for a in body["actions"]] == ["not_found", "not_found", "not_found"]
    assert body["outcome"] == "answered" and body["pending"] == []
    assert fresh(db, Restaurant, restaurant.id).is_open is True


def test_pausing_orders_waits_for_the_owner_then_runs_once(client, db, restaurant, owner):
    h = login(client, owner)
    with provider.use_model(ScriptedModel([call("set_store_open", store="Sharma Dhaba", open=False)])):
        body = chat(client, h, "pause orders, we're swamped", store_id=restaurant.id).json()
    [pending] = body["pending"]
    assert pending["action"] == "pause_orders"
    assert pending["summary"] == (
        "Pause new orders at Sharma Dhaba? It drops out of search until you switch it back on. "
        "Orders already placed carry on."
    )
    assert fresh(db, Restaurant, restaurant.id).is_open is True

    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])):
        assert confirm(client, h, pending["id"]).json()["answer"] == "New orders at Sharma Dhaba are paused."
    assert fresh(db, Restaurant, restaurant.id).is_open is False
    assert confirm(client, h, pending["id"]).status_code == 409
    [row] = rows(db, AIApproval)
    assert (row.status, row.entity_type, row.arguments) == ("EXECUTED", "restaurant", {"store_id": str(restaurant.id)})


def test_a_store_change_never_runs_without_the_servers_approval_record(db, restaurant, owner):
    """Even if the SDK ran the tool without pausing, it refuses without this exact approval."""
    args = json.dumps({"store": str(restaurant.id), "open": False})

    def invoke(approved):
        ctx = AIContext(user_id=owner.id, role=Role.STORE_OWNER, conversation_id=None, run_id=None, approved=approved)
        tool_ctx = ToolContext(context=ctx, tool_name="set_store_open", tool_call_id="c1", tool_arguments=args)
        return json.loads(asyncio.run(set_store_open.on_invoke_tool(tool_ctx, args)))

    assert invoke(None)["error"] == "rejected"
    assert invoke(Approved("resume_orders", restaurant.id))["error"] == "rejected"  # a different action
    assert fresh(db, Restaurant, restaurant.id).is_open is True
    assert invoke(Approved("pause_orders", restaurant.id))["data"]["outcome"] == "paused"


def test_switching_a_dish_off(client, db, restaurant, owner, make_item):
    dish = make_item(name="Butter Chicken")
    h = login(client, owner)
    with provider.use_model(ScriptedModel([call("set_item_availability", menu_item_id=str(dish.id), available=False)])):
        pending = chat(client, h, "switch off butter chicken").json()["pending"][0]
    assert pending["summary"] == (
        "Switch off Butter Chicken at Sharma Dhaba? Customers can't order it until you switch it back on."
    )
    with provider.use_model(ScriptedModel([say("Done.")])):
        confirm(client, h, pending["id"])
    assert fresh(db, MenuItem, dish.id).is_available is False


def test_a_kitchen_limit_change_goes_to_an_admin(client, db, restaurant, owner, admin):
    h = login(client, owner)
    with provider.use_model(
        ScriptedModel(
            [
                call(
                    "request_kitchen_capacity",
                    store="Sharma Dhaba",
                    orders_per_slot=12,
                    reason="Two new cooks start Monday",
                )
            ]
        )
    ):
        pending = chat(client, h, "raise my kitchen limit to 12").json()["pending"][0]
    assert pending["summary"].startswith("Ask QuickServe to change Sharma Dhaba's kitchen limit from 1000 to 12")
    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])):
        answer = confirm(client, h, pending["id"]).json()["answer"]
    assert answer == "Sent to QuickServe. You'll get a notification when an admin decides."
    assert fresh(db, Restaurant, restaurant.id).kitchen_capacity_per_slot is None  # not changed by the owner

    [request] = rows(db, AIApproval, AIApproval.kind == "admin")
    assert (request.action, request.entity_type, request.arguments, request.reason) == (
        "kitchen_capacity",
        "restaurant",
        {"per_slot": 12},
        "Two new cooks start Monday",
    )
    # The owner can't decide it; an admin can.
    decision = f"/api/v1/ai/approvals/{request.id}/decision"
    assert client.post(decision, json={"approve": True}, headers=h).status_code == 403
    r = client.post(decision, json={"approve": True, "note": "Go ahead"}, headers=login(client, admin))
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["result"]) == ("EXECUTED", "Kitchen limit set to 12 orders per slot.")
    assert fresh(db, Restaurant, restaurant.id).kitchen_capacity_per_slot == 12
    [event] = rows(db, OutboxEvent, OutboxEvent.event_type == "store.request_decided")
    [msg] = messages_for(event.event_type, event.payload)
    assert (msg.user_id, msg.title) == (str(owner.id), "Request approved")
    assert "kitchen limit to 12 orders per slot for Sharma Dhaba: done" in msg.body


def test_an_admin_changes_a_kitchen_limit_directly_after_confirming(client, db, restaurant, admin):
    h = login(client, admin)
    with provider.use_model(
        ScriptedModel([call("request_kitchen_capacity", store="Sharma", orders_per_slot=8, reason="Owner phoned in")])
    ):
        pending = chat(client, h, "set Sharma Dhaba to 8 per slot").json()["pending"][0]
    assert pending["summary"] == "Set Sharma Dhaba's kitchen limit to 8 orders per slot (now 1000)?"
    with provider.use_model(ScriptedModel([say("Done.")])):
        confirm(client, h, pending["id"])
    assert fresh(db, Restaurant, restaurant.id).kitchen_capacity_per_slot == 8
    assert rows(db, AIApproval, AIApproval.kind == "admin") == []


def test_a_suspended_owner_is_told_why(client, db, restaurant, owner):
    h = login(client, owner)  # logged in before the suspension
    with transaction(db):
        db.execute(
            StoreOwnerProfile.__table__.update()
            .where(StoreOwnerProfile.user_id == owner.id)
            .values(account_status=OwnerAccountStatus.SUSPENDED)
        )
    model = ScriptedModel([call("prep_times"), lambda seen: say(seen.last_output()["message"])])
    with provider.use_model(model):
        r = chat(client, h, "how fast?")
    body = r.json()
    assert body["answer"] == "Your store-owner account is suspended. Please contact QuickServe support."
    assert [a["status"] for a in body["actions"]] == ["not_allowed"]


# ---------- Review Intelligence ----------


def test_review_insights_counts_and_admin_only_tools(client, db, restaurant, owner, admin, review, other_store):
    review(2, "cold")
    review(5, "great taste")
    labelling.run(db)
    model = ScriptedModel(
        [
            call("review_summary"),
            lambda seen: say(f"{seen.outputs()[0]['data']['categories'][0]['negative_percent']}% mention cold food."),
        ]
    )
    with provider.use_model(model):
        body = chat(
            client, login(client, owner), "what do customers complain about?", assistant="review_insights"
        ).json()
    assert [a["status"] for a in body["actions"]] == ["ok"]
    assert body["answer"] == "50.0% mention cold food."
    # Comparing stores is for admins: an owner's model never even sees those tools.
    assert {"stores_with_complaint", "rider_review_summary"}.isdisjoint(model.requests[0].tool_names)

    store_b, _ = other_store
    review(1, "cold", store=store_b)
    review(1, "cold", store=store_b)
    labelling.run(db)
    model = ScriptedModel([call("stores_with_complaint", topic="TEMPERATURE"), say("ok")])
    with provider.use_model(model):
        chat(client, login(client, admin), "who has cold food?", assistant="review_insights")
    stores = model.requests[1].outputs()[0]["data"]["stores"]
    assert [(s["store"], s["negative"], s["negative_percent"]) for s in stores] == [
        ("Pind Balluchi", 2, 100.0),
        ("Sharma Dhaba", 1, 50.0),
    ]


def test_percentages_the_tools_never_said_are_blocked(client, db, restaurant, owner, review):
    review(2, "cold")
    labelling.run(db)
    with provider.use_model(ScriptedModel([call("review_summary"), say("About 80% of reviews mention cold food.")])):
        body = chat(client, login(client, owner), "complaints?", assistant="review_insights").json()
    assert body["outcome"] == "output_blocked"


def test_the_percent_check():
    facts = ['{"negative_percent": 33.3}']
    assert ungrounded_percents("33.3% of reviews, about 33 percent", facts) == []
    assert ungrounded_percents("nearly 40%", facts) == ["40"]


def test_customers_and_riders_cant_use_the_store_assistants(client, db, customer, rider):
    for someone in (customer, rider):
        h = login(client, someone)
        ids = [a["id"] for a in client.get("/api/v1/ai/status", headers=h).json()["assistants"]]
        assert "store_manager" not in ids and "review_insights" not in ids
        with provider.use_model(ScriptedModel([say("x")])):
            assert chat(client, h, "hi").status_code == 403


def test_labelling_never_loads_the_agents_sdk():
    """The worker labels reviews with a plain HTTP request: the SDK would cost
    ~60 MB in a process that shares 512 MB with the API (README, bug 17)."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from pydantic import SecretStr\n"
        "from app.core.config import Settings\n"
        "from app.modules.reviews import labelling\n"
        "s = Settings(ai_api_key=SecretStr('x'), ai_model='m', ai_base_url='http://127.0.0.1:9/v1', ai_request_timeout_seconds=2)\n"
        "try:\n"
        "    labelling.ask_model([(1, 'cold')], s)\n"
        "except labelling.LabelError:\n"
        "    pass\n"
        "print(any(m in sys.modules for m in ('agents', 'openai')))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip().splitlines()[-1] == "False"


def test_labelling_names_itself_instead_of_python_urllib(monkeypatch):
    """Groq's Cloudflare answers 403 to urllib's default User-Agent, so every
    labelling call on the live site fell back to keywords."""
    from app.core.config import Settings

    sent = []

    def fake_urlopen(request, timeout):
        sent.append(request)
        raise labelling.urllib.error.URLError("stop here")

    monkeypatch.setattr(labelling.urllib.request, "urlopen", fake_urlopen)
    s = Settings(ai_api_key=SecretStr("x"), ai_model="m", ai_base_url="http://127.0.0.1:9/v1")
    with pytest.raises(labelling.LabelError):
        labelling.ask_model([(1, "cold")], s)
    [request] = sent
    assert request.get_header("User-agent") == labelling.USER_AGENT
    assert not request.get_header("User-agent").startswith("Python-urllib")
