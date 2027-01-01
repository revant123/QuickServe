"""The Order Support agent end to end: HTTP -> agent -> tools -> services -> records.

A scripted model plays the LLM (tests/ai_fake.py), so these tests are exact
and free, and they test what QuickServe controls: which tools exist, what
each may see, what is recorded, and how failures look to the person.
"""

import pytest
from openai import APIConnectionError
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.modules.ai import provider
from app.modules.ai.guardrails import CARD_REPLY, UNVERIFIED_REPLY
from app.modules.ai.model import AIConversation, AIMessage, AIRun, AIToolCall
from app.modules.ai.retention import purge_old_conversations
from app.modules.orders import service as orders
from app.modules.payments import service as payments
from app.modules.payments.schema import SimulatedOutcome
from app.modules.users.model import Role
from tests.ai_fake import ScriptedModel, call, say
from tests.conftest import TEST_PASSWORD
from tests.helpers import order_payload


def login(client, user) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def ask(client, headers, message, conversation_id=None, assistant="order_support"):
    body = {"message": message, "assistant": assistant}
    if conversation_id:
        body["conversation_id"] = str(conversation_id)
    return client.post("/api/v1/ai/chat", json=body, headers=headers)


@pytest.fixture
def paid_order(db, restaurant, customer, make_item):
    order = orders.place_order(db, order_payload(restaurant, (make_item(price="150.00", stock=5), 2)), customer)
    payments.pay(db, order.id, "ai-pay-0001", SimulatedOutcome.success, customer)
    return db.get(type(order), order.id, populate_existing=True)


def runs(db):
    db.expire_all()
    return list(db.execute(select(AIRun).order_by(AIRun.created_at)).scalars())


def tool_calls(db):
    db.expire_all()
    return list(db.execute(select(AIToolCall).order_by(AIToolCall.created_at)).scalars())


# ---------- The main flow ----------


def test_customer_asks_why_their_order_has_not_arrived(client, db, customer, paid_order):
    total = str(paid_order.grand_total)
    model = ScriptedModel(
        [
            call("list_my_recent_orders", limit=3),
            lambda seen: call("diagnose_order", order_id=seen.last_output()["data"][0]["order_id"]),
            lambda seen: say(
                f"Sharma Dhaba hasn't accepted your ₹{total} order yet. {seen.last_output()['data']['findings'][0]['text']}"
            ),
        ]
    )
    with provider.use_model(model):
        r = ask(client, login(client, customer), "Why hasn't my order arrived?")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "answered"
    assert "hasn't accepted" in body["answer"]
    assert [(a["tool"], a["status"]) for a in body["actions"]] == [
        ("list_my_recent_orders", "ok"),
        ("diagnose_order", "ok"),
    ]
    assert body["actions"][1]["label"] == "Checked kitchen and delivery progress"

    # What the model was shown came from the real services.
    listed = model.requests[1].last_output()["data"]
    assert listed == [
        {
            "order_id": str(paid_order.id),
            "restaurant": "Sharma Dhaba",
            "status": "PAID",
            "total_rupees": total,
            "items": 2,
            "dishes": ["2 x Paneer Tikka"],
            "placed_at": listed[0]["placed_at"],
        }
    ]
    diagnosis = model.requests[2].last_output()["data"]
    assert diagnosis["status"] == "PAID" and diagnosis["findings"][0]["code"] == "AWAITING_ACCEPTANCE"
    assert diagnosis["options"] == ["cancel", "wait"]
    # The customer instructions were used, and the customer's tools offered.
    assert "talking to a customer" in model.requests[0].system
    assert model.requests[0].tool_names == [
        "list_my_recent_orders",
        "get_order_details",
        "diagnose_order",
        "create_support_ticket",
        "request_cancellation",
        "request_refund",
    ]

    [run] = runs(db)
    assert (run.agent, run.outcome, run.model, run.model_requests) == (
        "order_support",
        "answered",
        "scripted-test-model",
        3,
    )
    assert run.input_tokens == 300 and run.output_tokens == 60 and run.user_id == customer.id
    assert [(c.tool, c.status, c.arguments) for c in tool_calls(db)] == [
        ("list_my_recent_orders", "ok", {}),
        ("diagnose_order", "ok", {"order_id": str(paid_order.id)}),
    ]


def test_a_conversation_continues_with_its_history(client, db, customer, paid_order):
    h = login(client, customer)
    with provider.use_model(ScriptedModel([say("Hello! Which order do you mean?")])):
        first = ask(client, h, "hi").json()
    model = ScriptedModel([say("Thanks, looking now.")])
    with provider.use_model(model):
        second = ask(client, h, "the paneer one", conversation_id=first["conversation_id"]).json()
    assert second["conversation_id"] == first["conversation_id"]
    # The model received the earlier turn as history.
    assert model.requests[0].user_texts() == ["hi", "the paneer one"]

    detail = client.get(f"/api/v1/ai/conversations/{first['conversation_id']}", headers=h).json()
    assert detail["title"] == "hi"
    assert [(m["role"], m["text"]) for m in detail["messages"]] == [
        ("user", "hi"),
        ("assistant", "Hello! Which order do you mean?"),
        ("user", "the paneer one"),
        ("assistant", "Thanks, looking now."),
    ]


# ---------- Isolation and permissions ----------


def test_a_customer_cannot_see_another_customers_order(client, db, make_user, paid_order):
    other = make_user(Role.CUSTOMER)
    model = ScriptedModel(
        [
            call("diagnose_order", order_id=str(paid_order.id)),  # e.g. an id pasted from somewhere
            call("get_order_details", order_id=str(paid_order.id)),
            say("I couldn't find that order on your account."),
        ]
    )
    with provider.use_model(model):
        r = ask(client, login(client, other), f"What's the status of order {paid_order.id}?")
    assert r.status_code == 200
    # The model got "not found" and nothing about the order: not even that it exists.
    for seen in model.requests[1:]:
        out = seen.last_output()
        assert out == {"error": "not_found", "message": "Nothing found for this account with that id."}
    assert [c.status for c in tool_calls(db)] == ["not_found", "not_found"]
    assert "Sharma Dhaba" not in str([s.items for s in model.requests])


def test_customers_list_tool_shows_only_their_own_orders(client, db, make_user, paid_order):
    other = make_user(Role.CUSTOMER)
    model = ScriptedModel([call("list_my_recent_orders"), say("You have no orders yet.")])
    with provider.use_model(model):
        ask(client, login(client, other), "show my orders")
    assert model.requests[1].last_output() == {"data": []}


def test_admin_uses_support_mode_and_sees_any_order(client, db, admin, paid_order):
    model = ScriptedModel([call("diagnose_order", order_id=str(paid_order.id)), say("Waiting for the restaurant.")])
    with provider.use_model(model):
        r = ask(client, login(client, admin), f"check {paid_order.id}")
    # Failed once in five full runs and never again: say everything if it does.
    assert r.status_code == 200 and r.json()["actions"][0]["status"] == "ok", (r.status_code, r.text, model.requests)
    assert "support admin" in model.requests[0].system


def test_tools_check_the_role_themselves(client, db, admin, paid_order):
    # Even if a model calls a tool meant for customers, the tool refuses.
    model = ScriptedModel([call("list_my_recent_orders"), say("Please give me an order id.")])
    with provider.use_model(model):
        ask(client, login(client, admin), "show orders")
    assert model.requests[1].last_output()["error"] == "not_allowed"
    assert tool_calls(db)[0].status == "not_allowed"


@pytest.mark.parametrize("role", [Role.RIDER, Role.STORE_OWNER])
def test_other_roles_cannot_use_the_order_assistant(client, make_user, role):
    with provider.use_model(ScriptedModel([])):
        r = ask(client, login(client, make_user(role)), "hello")
    assert r.status_code == 403


def test_a_made_up_order_id_is_an_invalid_argument(client, db, customer):
    model = ScriptedModel([call("get_order_details", order_id="order-42"), say("Which order do you mean?")])
    with provider.use_model(model):
        ask(client, login(client, customer), "order 42?")
    assert model.requests[1].last_output()["error"] == "invalid_arguments"
    assert tool_calls(db)[0].status == "invalid_arguments"


def test_someone_elses_conversation_is_not_found(client, db, customer, make_user):
    with provider.use_model(ScriptedModel([say("Hi!")])):
        conv = ask(client, login(client, customer), "hi").json()["conversation_id"]
    stranger = login(client, make_user(Role.CUSTOMER))
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=stranger).status_code == 404
    assert client.delete(f"/api/v1/ai/conversations/{conv}", headers=stranger).status_code == 404
    with provider.use_model(ScriptedModel([])):
        assert ask(client, stranger, "continue", conversation_id=conv).status_code == 404
    assert client.get("/api/v1/ai/conversations", headers=stranger).json() == []


# ---------- Guardrails ----------


def test_card_numbers_never_reach_the_model(client, db, customer):
    model = ScriptedModel([])
    with provider.use_model(model):
        r = ask(client, login(client, customer), "refund to my card 4111 1111 1111 1111 please")
    assert r.json()["outcome"] == "input_blocked" and r.json()["answer"] == CARD_REPLY
    assert model.requests == []  # blocked before any model call
    assert runs(db)[0].outcome == "input_blocked"


def test_an_invented_amount_is_stopped(client, db, customer, paid_order):
    model = ScriptedModel(
        [call("get_order_details", order_id=str(paid_order.id)), say("You'll get a ₹999 refund for the delay.")]
    )
    with provider.use_model(model):
        r = ask(client, login(client, customer), "refund?")
    assert r.json()["outcome"] == "output_blocked" and r.json()["answer"] == UNVERIFIED_REPLY
    assert runs(db)[0].outcome == "output_blocked"


# ---------- Failures ----------


def test_no_provider_configured_is_a_clear_503(client, customer):
    assert not get_settings().ai_configured
    r = ask(client, login(client, customer), "hello")
    assert r.status_code == 503 and "isn't set up" in r.json()["detail"]
    status = client.get("/api/v1/ai/status", headers=login(client, customer)).json()
    assert status["configured"] is False and status["provider"] is None
    assert [a["id"] for a in status["assistants"]] == ["general", "order_support", "customer_ordering"]


def test_llm_failure_or_timeout_is_a_503_and_is_recorded(client, db, customer):
    import httpx2

    h = login(client, customer)
    with provider.use_model(ScriptedModel([APIConnectionError(request=httpx2.Request("POST", "https://llm.example"))])):
        r = ask(client, h, "hello")
    assert r.status_code == 503 and "didn't respond" in r.json()["detail"]
    with provider.use_model(ScriptedModel([TimeoutError()])):
        assert ask(client, h, "hello again").status_code == 503
    assert [(r.outcome, r.error.split(":")[0]) for r in runs(db)] == [
        ("llm_error", "APIConnectionError"),
        ("timeout", "TimeoutError"),
    ]


def test_the_providers_error_is_logged_for_the_operator(client, db, customer, caplog):
    """Found on the live site: every reply was "didn't respond" and the logs said only
    "400 Bad Request". The provider's message is what tells you why."""
    import httpx2
    from openai import BadRequestError

    body = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}
    response = httpx2.Response(400, json=[body], request=httpx2.Request("POST", "https://llm.example"))
    with provider.use_model(ScriptedModel([BadRequestError("Error code: 400", response=response, body=[body])])):
        assert ask(client, login(client, customer), "hello").status_code == 503
    [record] = [r for r in caplog.records if r.getMessage() == "ai provider error"]
    assert record.levelname == "WARNING"
    assert record.fields["status"] == 400 and record.fields["error_type"] == "BadRequestError"
    assert record.fields["agent"] == "order_support"
    # Gemini sends a JSON list, so the client's own text is just "Error code: 400".
    # The reason must still reach the log and the run record.
    assert "API key not valid" in record.fields["detail"]
    assert "API key not valid" in runs(db)[0].error


def test_a_busy_provider_says_so(client, db, customer):
    """Groq's free tier allows a few thousand tokens a minute: two quick questions can hit it."""
    import httpx2
    from openai import RateLimitError

    from app.modules.ai.service import BUSY_REPLY

    response = httpx2.Response(
        429, json={"error": {"message": "Rate limit reached"}}, request=httpx2.Request("POST", "https://llm.example")
    )
    with provider.use_model(ScriptedModel([RateLimitError("Error code: 429", response=response, body=None)])):
        r = ask(client, login(client, customer), "hello")
    assert (r.status_code, r.json()["detail"]) == (503, BUSY_REPLY)
    assert runs(db)[0].outcome == "rate_limited"


def test_a_runaway_tool_loop_stops_at_max_turns(client, db, customer, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_max_turns", 2)
    with provider.use_model(ScriptedModel([call("list_my_recent_orders")] * 3)):
        r = ask(client, login(client, customer), "loop")
    assert r.json()["outcome"] == "max_turns"


def test_hourly_limit_per_person(client, customer, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_messages_per_hour", 1)
    h = login(client, customer)
    with provider.use_model(ScriptedModel([say("one")])):
        assert ask(client, h, "one").status_code == 200
        r = ask(client, h, "two")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


# ---------- Retention ----------


def test_delete_and_retention(client, db, customer):
    h = login(client, customer)
    with provider.use_model(ScriptedModel([say("a"), say("b")])):
        keep = ask(client, h, "keep me").json()["conversation_id"]
        old = ask(client, h, "old one").json()["conversation_id"]
    db.execute(text("UPDATE ai_conversations SET updated_at = now() - interval '31 days' WHERE id = :id"), {"id": old})
    db.commit()
    assert purge_old_conversations(db) == 1
    assert client.get(f"/api/v1/ai/conversations/{old}", headers=h).status_code == 404
    # Its messages went with it; its run stays for the metrics, unlinked.
    assert db.scalar(select(func.count()).select_from(AIMessage).where(AIMessage.conversation_id == old)) == 0
    assert db.scalar(select(func.count()).select_from(AIRun).where(AIRun.conversation_id.is_(None))) == 1

    assert client.delete(f"/api/v1/ai/conversations/{keep}", headers=h).status_code == 204
    assert db.scalar(select(func.count()).select_from(AIConversation)) == 0
