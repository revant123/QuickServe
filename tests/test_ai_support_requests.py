"""Phase 2: cancellations, refunds and tickets through the assistant.

Covers the spec's sensitive-action scenarios: a customer requesting a refund,
an agent requesting a sensitive operation without approval, duplicate tool
execution, and someone else trying to answer a confirmation.
"""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from app.modules.ai import provider, requests
from app.modules.ai.model import AIApproval
from app.modules.ai.requests import Plan, plan_for
from app.modules.notifications.templates import messages_for
from app.modules.orders import service as orders
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.outbox.model import OutboxEvent
from app.modules.payments import service as payments
from app.modules.payments.model import Payment, PaymentStatus
from app.modules.payments.schema import SimulatedOutcome
from app.modules.support.model import SupportTicket
from app.modules.users.model import Role
from tests.ai_fake import ScriptedModel, call, say
from tests.helpers import order_payload, rider_steps
from tests.test_ai_order_support import ask, login


@pytest.fixture
def paid_order(db, restaurant, customer, make_item):
    order = orders.place_order(db, order_payload(restaurant, (make_item(price="150.00", stock=5), 2)), customer)
    payments.pay(db, order.id, f"pay-{order.id}", SimulatedOutcome.success, customer)
    return order


def fresh(db, order):
    return db.get(Order, order.id, populate_existing=True)


def payment_status(db, order):
    db.expire_all()
    return db.scalar(select(Payment.status).where(Payment.order_id == order.id))


def approvals(db, kind=None):
    db.expire_all()
    stmt = select(AIApproval).order_by(AIApproval.created_at)
    if kind:
        stmt = stmt.where(AIApproval.kind == kind)
    return list(db.execute(stmt).scalars())


def confirm(client, headers, approval_id, approve=True):
    return client.post(f"/api/v1/ai/confirmations/{approval_id}", json={"approve": approve}, headers=headers)


# ---------- The rules (pure) ----------


@pytest.mark.parametrize(
    ("status", "cancel", "refund"),
    [
        (S.PLACED, Plan.CANCEL_NOW, Plan.NOTHING_PAID),
        (S.PAID, Plan.CANCEL_NOW, Plan.CANCEL_NOW),
        (S.ACCEPTED, Plan.ASK_SUPPORT, Plan.ASK_SUPPORT),
        (S.PREPARING, Plan.ASK_SUPPORT, Plan.ASK_SUPPORT),
        (S.READY, Plan.NOT_POSSIBLE, Plan.TICKET),  # the state machine allows only pickup from READY
        (S.OUT_FOR_DELIVERY, Plan.NOT_POSSIBLE, Plan.TICKET),
        (S.DELIVERED, Plan.ALREADY_ENDED, Plan.TICKET),
        (S.CANCELLED, Plan.ALREADY_ENDED, Plan.ALREADY_ENDED),
    ],
)
def test_what_each_status_allows(status, cancel, refund):
    assert plan_for("cancel", status) is cancel
    assert plan_for("refund", status) is refund


# ---------- Cancelling before the restaurant accepts: the customer confirms ----------


def test_cancel_waits_for_the_customer_then_runs_once(client, db, customer, paid_order):
    h = login(client, customer)
    with provider.use_model(
        ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="Ordered by mistake")])
    ):
        r = ask(client, h, "cancel my order please")
    body = r.json()
    assert body["outcome"] == "needs_confirmation"
    [pending] = body["pending"]
    assert pending["action"] == "cancel_order"
    assert pending["summary"] == f"Cancel your ₹{paid_order.grand_total} order from Sharma Dhaba and refund it in full?"
    # Nothing has happened yet: the model asked, the backend waits for the customer.
    assert fresh(db, paid_order).status is S.PAID
    [row] = approvals(db)
    assert (row.status, row.reason, row.arguments) == (
        "PENDING",
        "Ordered by mistake",
        {"order_id": str(paid_order.id)},
    )
    assert row.run_state  # the paused run, server-side only
    assert "run_state" not in json.dumps(body)

    model = ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])
    with provider.use_model(model):
        r = confirm(client, h, pending["id"])
    assert r.status_code == 200, r.text
    assert r.json()["answer"] == "Cancelled. A full refund was issued."
    assert r.json()["actions"] == [
        {"tool": "request_cancellation", "label": "Requested a cancellation", "status": "ok"}
    ]
    assert fresh(db, paid_order).status is S.CANCELLED
    assert payment_status(db, paid_order) is PaymentStatus.REFUNDED
    [row] = approvals(db)
    assert (row.status, row.decided_by, row.run_state) == ("EXECUTED", customer.id, None)

    # A double click can't run it again.
    with provider.use_model(ScriptedModel([])):
        again = confirm(client, h, pending["id"])
    assert again.status_code == 409


def test_declining_does_nothing(client, db, customer, paid_order):
    h = login(client, customer)
    with provider.use_model(
        ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="changed my mind")])
    ):
        pending = ask(client, h, "cancel it").json()["pending"][0]
    model = ScriptedModel([say("Okay, I've left your order as it is.")])
    with provider.use_model(model):
        r = confirm(client, h, pending["id"], approve=False)
    assert r.json()["answer"] == "Okay, I've left your order as it is."
    # The model was told the customer declined; the tool never ran.
    assert model.requests[0].items[-1]["output"] == "The customer chose not to go ahead, so nothing was done."
    assert fresh(db, paid_order).status is S.PAID
    assert approvals(db)[0].status == "REJECTED"


def test_only_the_customer_who_was_asked_can_confirm(client, db, customer, make_user, paid_order):
    with provider.use_model(ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="x")])):
        pending = ask(client, login(client, customer), "cancel").json()["pending"][0]
    for intruder in (make_user(Role.CUSTOMER), make_user(Role.ADMIN)):
        with provider.use_model(ScriptedModel([])):
            assert confirm(client, login(client, intruder), pending["id"]).status_code == 404
    assert fresh(db, paid_order).status is S.PAID


def test_a_confirmation_expires(client, db, customer, paid_order):
    h = login(client, customer)
    with provider.use_model(ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="x")])):
        pending = ask(client, h, "cancel").json()["pending"][0]
    db.execute(text("UPDATE ai_approvals SET expires_at = now() - interval '1 minute'"))
    db.commit()
    with provider.use_model(ScriptedModel([])):
        r = confirm(client, h, pending["id"])
    assert r.status_code == 409 and "too long" in r.json()["detail"]
    assert approvals(db)[0].status == "EXPIRED" and fresh(db, paid_order).status is S.PAID


def test_a_new_message_replaces_an_unanswered_confirmation(client, db, customer, paid_order):
    h = login(client, customer)
    with provider.use_model(ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="x")])):
        first = ask(client, h, "cancel").json()
    model = ScriptedModel([say("Sure, what else?")])
    with provider.use_model(model):
        ask(client, h, "actually, never mind", conversation_id=first["conversation_id"])
    assert approvals(db)[0].status == "EXPIRED"
    # The unanswered tool call isn't sent to the model again (providers refuse a call with no result).
    assert not any(i.get("type") == "function_call" for i in model.requests[0].items)
    with provider.use_model(ScriptedModel([])):
        assert confirm(client, h, first["pending"][0]["id"]).status_code == 409


# ---------- After acceptance: support decides ----------


@pytest.fixture
def accepted_order(db, paid_order, owner):
    orders.change_status(db, paid_order.id, S.ACCEPTED, owner)
    return paid_order


def ask_support_to_cancel(client, customer, order):
    h = login(client, customer)
    with provider.use_model(
        ScriptedModel([call("request_cancellation", order_id=str(order.id), reason="It's taking too long")])
    ):
        pending = ask(client, h, "cancel please").json()["pending"][0]
    model = ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])
    with provider.use_model(model):
        out = confirm(client, h, pending["id"]).json()
    return pending, out, model


def test_after_acceptance_the_request_goes_to_support(client, db, customer, admin, accepted_order):
    pending, out, first_model = ask_support_to_cancel(client, customer, accepted_order)
    assert "Ask our support team to cancel" in pending["summary"]
    assert out["answer"].startswith("Sent to our support team")
    assert fresh(db, accepted_order).status is S.ACCEPTED  # nothing executed by the assistant

    [request] = approvals(db, "admin")
    assert (request.status, request.action, request.requesting_agent) == ("PENDING", "cancel_order", "order_support")
    assert request.entity_id == accepted_order.id and request.reason == "It's taking too long"

    # Asking again returns the same request.
    _, again, second_model = ask_support_to_cancel(client, customer, accepted_order)
    assert len(approvals(db, "admin")) == 1
    assert first_model.requests[0].last_output()["data"]["already_requested"] is False
    assert second_model.requests[0].last_output()["data"]["already_requested"] is True

    inbox = client.get("/api/v1/ai/approvals?status=PENDING", headers=login(client, admin)).json()
    assert [(a["id"], a["requester_name"]) for a in inbox] == [(str(request.id), customer.name)]
    assert client.get("/api/v1/ai/approvals", headers=login(client, customer)).status_code == 403


def test_admin_approval_cancels_and_refunds_exactly_once(client, db, customer, admin, accepted_order):
    ask_support_to_cancel(client, customer, accepted_order)
    [request] = approvals(db, "admin")
    h = login(client, admin)
    r = client.post(
        f"/api/v1/ai/approvals/{request.id}/decision", json={"approve": True, "note": "Late kitchen"}, headers=h
    )
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["decision_note"]) == ("EXECUTED", "Late kitchen")
    order = fresh(db, accepted_order)
    assert order.status is S.CANCELLED and payment_status(db, order) is PaymentStatus.REFUNDED
    event = db.execute(select(OutboxEvent).where(OutboxEvent.event_type == "support.request_decided")).scalar_one()
    assert event.payload["status"] == "EXECUTED" and event.payload["customer_id"] == str(customer.id)

    again = client.post(f"/api/v1/ai/approvals/{request.id}/decision", json={"approve": True}, headers=h)
    assert again.status_code == 409


def test_admin_rejection_leaves_the_order_alone(client, db, customer, admin, accepted_order):
    ask_support_to_cancel(client, customer, accepted_order)
    [request] = approvals(db, "admin")
    r = client.post(
        f"/api/v1/ai/approvals/{request.id}/decision",
        json={"approve": False, "note": "Almost ready"},
        headers=login(client, admin),
    )
    assert r.json()["status"] == "REJECTED"
    assert fresh(db, accepted_order).status is S.ACCEPTED


def test_an_order_that_moved_on_fails_cleanly(client, db, customer, admin, owner, accepted_order):
    ask_support_to_cancel(client, customer, accepted_order)
    orders.change_status(db, accepted_order.id, S.PREPARING, owner)
    orders.change_status(db, accepted_order.id, S.READY, owner)  # can't be cancelled from READY
    [request] = approvals(db, "admin")
    r = client.post(f"/api/v1/ai/approvals/{request.id}/decision", json={"approve": True}, headers=login(client, admin))
    assert r.json()["status"] == "FAILED" and "READY" in r.json()["result"]
    assert fresh(db, accepted_order).status is S.READY


def test_pending_admin_requests_expire_with_a_notification(client, db, customer, accepted_order):
    ask_support_to_cancel(client, customer, accepted_order)
    db.execute(text("UPDATE ai_approvals SET expires_at = now() - interval '1 minute' WHERE kind = 'admin'"))
    db.commit()
    assert requests.expire(db) == 1
    assert approvals(db, "admin")[0].status == "EXPIRED"
    event = db.execute(select(OutboxEvent).where(OutboxEvent.event_type == "support.request_decided")).scalar_one()
    [msg] = messages_for(event.event_type, event.payload)
    assert msg.title == "Request expired" and msg.user_id == str(customer.id)


# ---------- Refunds after pickup: a ticket, no confirmation needed ----------


def test_refund_for_a_delivered_order_opens_a_ticket(client, db, customer, owner, rider, paid_order):
    for s in (S.ACCEPTED, S.PREPARING, S.READY):
        orders.change_status(db, paid_order.id, s, owner)
    rider_steps(db, paid_order.id, rider)
    h = login(client, customer)
    script = [
        call("request_refund", order_id=str(paid_order.id), reason="Paneer was cold"),
        say("A support agent will review it."),
    ]
    with provider.use_model(ScriptedModel(list(script))):
        r = ask(client, h, "I want a refund, the food was cold")
    assert r.json()["outcome"] == "answered" and r.json()["pending"] == []  # no confirmation for a ticket
    db.expire_all()
    [ticket] = db.execute(select(SupportTicket)).scalars()
    assert (ticket.category.value, ticket.source, ticket.description) == ("REFUND", "ai_assistant", "Paneer was cold")
    # Asking again doesn't open a second ticket.
    model = ScriptedModel([call("request_refund", order_id=str(paid_order.id), reason="Paneer was cold"), say("ok")])
    with provider.use_model(model):
        ask(client, h, "refund again?")
    assert model.requests[1].last_output()["data"]["already_open"] is True
    assert len(list(db.execute(select(SupportTicket)).scalars())) == 1


def test_cancel_once_food_is_ready_is_refused_without_asking(client, db, customer, owner, paid_order):
    for s in (S.ACCEPTED, S.PREPARING, S.READY):
        orders.change_status(db, paid_order.id, s, owner)
    model = ScriptedModel(
        [call("request_cancellation", order_id=str(paid_order.id), reason="late"), say("It can't be cancelled now.")]
    )
    with provider.use_model(model):
        r = ask(client, login(client, customer), "cancel")
    assert r.json()["pending"] == [] and model.requests[1].last_output()["data"]["outcome"] == "not_possible"


def test_a_customer_cannot_request_anything_for_someone_elses_order(client, db, make_user, paid_order):
    model = ScriptedModel([call("request_cancellation", order_id=str(paid_order.id), reason="x"), say("Not found.")])
    with provider.use_model(model):
        r = ask(client, login(client, make_user(Role.CUSTOMER)), "cancel")
    assert r.json()["pending"] == []  # nothing to confirm: it isn't theirs
    assert model.requests[1].last_output()["error"] == "not_found"
    assert approvals(db) == [] and fresh(db, paid_order).status is S.PAID


# ---------- Support tickets (REST) ----------


def test_tickets_over_rest(client, db, customer, admin, make_user, paid_order):
    h = login(client, customer)
    body = {"order_id": str(paid_order.id), "category": "MISSING_OR_WRONG_ITEM", "description": "No raita in the bag"}
    first = client.post("/api/v1/support/tickets", json=body, headers=h)
    assert first.status_code == 201 and first.json()["status"] == "OPEN"
    assert client.post("/api/v1/support/tickets", json=body, headers=h).json()["id"] == first.json()["id"]
    stranger = login(client, make_user(Role.CUSTOMER))
    assert client.post("/api/v1/support/tickets", json=body, headers=stranger).status_code == 404

    ha = login(client, admin)
    [row] = client.get("/api/v1/admin/support/tickets?status=OPEN", headers=ha).json()
    assert (row["customer_name"], row["restaurant_name"]) == (customer.name, "Sharma Dhaba")
    tid = row["id"]
    r = client.patch(
        f"/api/v1/admin/support/tickets/{tid}", json={"status": "RESOLVED", "note": "Refunded raita"}, headers=ha
    )
    assert r.json()["status"] == "RESOLVED" and r.json()["resolution_note"] == "Refunded raita"
    bad = client.patch(f"/api/v1/admin/support/tickets/{tid}", json={"status": "IN_PROGRESS"}, headers=ha)
    assert bad.status_code == 409  # reopen first
    assert client.get("/api/v1/admin/support/tickets", headers=h).status_code == 403


def test_decision_notifications_read_well():
    base = {"customer_id": "c1", "restaurant_name": "Sharma Dhaba", "action": "cancel_order", "note": None}
    assert messages_for("support.request_decided", {**base, "status": "EXECUTED"})[0].title == "Cancellation approved"
    rejected = messages_for("support.request_decided", {**base, "status": "REJECTED", "note": "Almost ready"})[0]
    assert rejected.body == "Support couldn't cancel your order from Sharma Dhaba. Note from support: Almost ready"
    assert messages_for("support.request_decided", {**base, "status": "APPROVED"}) == []


def test_expired_rows_lose_their_saved_run(db, customer, paid_order):
    approval = AIApproval(
        kind="confirmation",
        action="cancel_order",
        summary="x",
        requested_by=customer.id,
        requesting_agent="order_support",
        entity_type="order",
        entity_id=paid_order.id,
        run_state='{"state": "..."}',
        expires_at=db.scalar(text("SELECT now()")) - timedelta(minutes=1),
    )
    db.add(approval)
    db.commit()
    assert requests.expire(db) == 1
    db.refresh(approval)
    assert (approval.status, approval.run_state) == ("EXPIRED", None)
