"""Phase 5: the batching preview, the rule-by-rule check, and the Batching
assistant. The phase's "done when": incompatible, capacity and deadline cases.

The pure checks use test_delivery.py's planner fixtures (a restaurant in
Sector 17; A and B close together ~1 km out; C ~1.9 km from them). The rest
use test_nearby.py's READY orders, with a long batching window so orders wait
for a partner instead of being batched the moment they're READY.
"""

import asyncio
import json
from datetime import timedelta

from agents.tool_context import ToolContext
from sqlalchemy import select

from app.core.exceptions import Conflict
from app.modules.ai import provider
from app.modules.ai.context import AIContext, Approved
from app.modules.ai.model import AIApproval
from app.modules.ai.tools.batching_tools import create_batch, group_id
from app.modules.delivery import batch_plan, dispatcher
from app.modules.delivery.config import rules
from app.modules.delivery.model import (
    AssignmentStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAssignment,
    RiderProfile,
)
from app.modules.delivery.planning import Job, build_batches, check_group
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status
from app.modules.users.model import Role
from tests import test_delivery, test_nearby
from tests.ai_fake import ScriptedModel, call, say
from tests.conftest import set_dispatch
from tests.helpers import go_online
from tests.test_ai_order_support import ask, login

A, B, C = test_delivery.A, test_delivery.B, test_delivery.C
job, RULES, travel, T0, REST = (
    test_delivery.job,
    test_delivery.RULES,
    test_delivery.travel,
    test_delivery.T0,
    test_delivery.REST,
)
dish, ready = test_nearby.dish, test_nearby.ready  # the same fixtures


def waiting_mode():
    """Orders wait for a partner: a long batching window, and room for 3 per trip
    so a pair isn't "full" (a full trip goes out at once)."""
    set_dispatch(batching_window_seconds=600, max_batch_orders=3)


def big_bag(db, rider, size=3):
    db.query(RiderProfile).filter(RiderProfile.user_id == rider.id).update({"max_orders": size})
    db.commit()


def by_rule(result) -> dict:
    return {c.rule: c for c in result.checks}


def rules_with(**overrides):
    base = dict(max_batch_orders=2, batch_radius_km=1.5, max_extra_minutes=8, max_route_minutes=45, handover_minutes=3)
    return rules(type("Cfg", (), {**base, **overrides})())


# ---------- check_group: every rule, with numbers (no database) ----------


def test_a_good_pair_passes_every_rule_with_the_best_stop_order():
    result = check_group([job("B", B), job("A", A)], RULES, travel)
    assert result.ok
    assert [c.rule for c in result.checks] == [
        "one_restaurant",
        "size",
        "close_together",
        "windows_overlap",
        "route_length",
        "on_time",
        "extra_wait",
    ]
    assert [j.order_id for j in result.best.jobs] == ["A", "B"]  # the nearer door first, as the planner does
    assert by_rule(result)["size"].detail == "2 orders; a trip can carry at most 2."
    assert by_rule(result)["close_together"].detail.endswith("km apart; the limit is 1.5 km.")


def test_the_check_agrees_with_the_planner():
    """Whatever build_batches puts together passes; what it keeps apart fails."""
    together = next(
        b for b in build_batches([job("A", A), job("B", B), job("C", C)], RULES, travel) if len(b.jobs) == 2
    )
    assert check_group(together.jobs, RULES, travel).ok
    assert not check_group([job("A", A), job("C", C)], RULES, travel).ok


def test_incompatible_orders_from_two_restaurants():
    result = check_group([job("A", A), job("B", B, restaurant="r2")], RULES, travel)
    assert not result.ok and result.best is None
    assert by_rule(result)["one_restaurant"].ok is False
    assert "route_length" not in by_rule(result)  # one pickup is the premise of every route rule


def test_doors_too_far_apart():
    north = test_delivery.GeoPoint(lat=30.7463, lng=76.7860)  # also ~1 km out, on the other side
    c = by_rule(check_group([job("A", A), job("N", north)], RULES, travel))["close_together"]
    assert c.ok is False and c.detail.startswith("The farthest two doors (#A, #N) are 1.")


def test_capacity_a_bag_too_small():
    """The limit is the setting, capped by the biggest bag of a rider online."""
    result = check_group([job("A", A), job("B", B)], rules_with(max_batch_orders=1), travel)
    assert (by_rule(result)["size"].ok, by_rule(result)["size"].detail) == (
        False,
        "2 orders; a trip can carry at most 1.",
    )


def test_deadline_a_promise_that_would_be_broken():
    result = check_group([job("A", A, deadline_min=3.5), job("B", B, deadline_min=4)], RULES, travel)
    on_time = by_rule(result)["on_time"]
    assert not result.ok and on_time.ok is False
    assert " min after its promised time." in on_time.detail


def test_windows_that_dont_overlap():
    dinner = Job("D", "r1", REST, (B.lat, B.lng), T0, T0 + timedelta(hours=5), T0 + timedelta(hours=5, minutes=30))
    w = by_rule(check_group([job("A", A), dinner], RULES, travel))["windows_overlap"]
    assert (w.ok, w.detail) == (False, "#A and #D want their food at times that don't overlap.")


def test_extra_wait_over_the_limit():
    e = by_rule(check_group([job("A", A), job("B", B)], rules_with(max_extra_minutes=1), travel))["extra_wait"]
    assert e.ok is False and e.detail.endswith("the limit is 1 min.")


# ---------- the preview: what dispatch would do (database, no writes) ----------


def test_the_preview_shows_waiting_orders_and_what_the_planner_would_do(db, ready):
    waiting_mode()
    first, second = ready(A), ready(B)
    p = batch_plan.preview(db)
    assert {w.order_id for w in p.waiting_orders} == {first.id, second.id}
    assert p.waiting_orders[0].restaurant == "Sharma Dhaba"
    [pair] = p.would_form
    assert sorted(pair.refs) == sorted("#" + str(o.id)[:8] for o in (first, second))
    assert pair.goes_now is False
    assert pair.why.startswith("waiting up to ") and pair.why.endswith(" s more for a partner")
    s = p.settings
    assert (p.riders_free, s.enforce_rider_capacity, s.max_batch_orders, s.max_batch_orders_now) == (0, False, 3, 3)


def test_a_full_trip_goes_out_at_once_and_waits_for_a_rider(db, ready):
    set_dispatch(batching_window_seconds=600)  # 2 per trip: a pair is full
    ready(A), ready(B)
    p = batch_plan.preview(db)
    assert p.waiting_orders == [] and p.would_form == []
    [pending] = p.pending_batches
    assert (pending.orders, pending.stage, pending.turned_down_by) == (2, "looking_for_rider", 0)


def test_the_preview_and_check_write_nothing(db, ready):
    waiting_mode()
    a, b = ready(A), ready(B)
    before = (db.query(DeliveryBatch).count(), db.query(RiderAssignment).count())
    batch_plan.preview(db)
    result, problems = batch_plan.check(db, [a.id, b.id])
    assert result.ok and problems == []
    db.expire_all()
    assert (db.query(DeliveryBatch).count(), db.query(RiderAssignment).count()) == before


def test_check_reports_orders_that_cant_be_batched_at_all(db, ready):
    waiting_mode()
    a = ready(A)
    dispatcher.run(db, no_wait=True)  # now it's in a batch
    b = ready(B)
    _, problems = batch_plan.check(db, [a.id, b.id])
    assert problems == [f"#{str(a.id)[:8]} is already in a batch."]


def test_a_rider_online_with_a_small_bag_caps_the_size(db, ready, rider):
    waiting_mode()
    big_bag(db, rider, 1)
    go_online(db, rider)
    a, b = ready(A), ready(B)
    result, _ = batch_plan.check(db, [a.id, b.id])
    assert by_rule(result)["size"].detail == "2 orders; a trip can carry at most 1."


# ---------- make_batch: the only write, checked again ----------


def test_make_batch_saves_the_checked_trip_and_offers_it(db, ready, admin, rider):
    waiting_mode()
    big_bag(db, rider)
    a, b = ready(B), ready(A)
    go_online(db, rider)  # the pass this runs leaves the pair waiting for a third order
    made = dispatcher.make_batch(db, [a.id, b.id], admin, "pair them")
    assert (made.orders, made.restaurant) == (2, "Sharma Dhaba")
    seq = [
        r.order_id
        for r in db.execute(
            select(DeliveryBatchOrder)
            .where(DeliveryBatchOrder.batch_id == made.batch_id)
            .order_by(DeliveryBatchOrder.sequence)
        ).scalars()
    ]
    assert seq == [b.id, a.id]  # A's door first
    [offer] = db.execute(select(RiderAssignment).where(RiderAssignment.batch_id == made.batch_id)).scalars().all()
    assert (offer.rider_id, offer.status) == (rider.id, AssignmentStatus.OFFERED)


def test_make_batch_refuses_what_changed(db, ready, admin, owner):
    waiting_mode()
    a, b = ready(A), ready(B)
    dispatcher.make_batch(db, [a.id, b.id], admin, "pair")
    try:
        dispatcher.make_batch(db, [a.id, b.id], admin, "again")
        raise AssertionError("expected a conflict")
    except Conflict as exc:
        assert "already in a batch" in str(exc)


def test_make_batch_applies_every_rule_itself(db, ready, admin):
    """Not only the assistant's check: make_batch refuses a grouping the planner forbids."""
    waiting_mode()
    a, far = ready(A), ready(test_nearby.FAR)
    try:
        dispatcher.make_batch(db, [a.id, far.id], admin, "try it")
        raise AssertionError("expected a conflict")
    except Conflict as exc:
        assert str(exc).startswith("Not possible now: The farthest two doors")
    db.expire_all()
    assert db.query(DeliveryBatch).count() == 0


# ---------- the assistant ----------


def test_admin_asks_whats_waiting_and_checks_a_grouping(client, db, admin, ready):
    waiting_mode()
    a = ready(A)
    model = ScriptedModel(
        [
            call("batching_preview"),
            lambda seen: call("check_batch", orders=[seen.last_output()["data"]["waiting_orders"][0]["ref"]]),
            lambda seen: say(seen.last_output()["data"]["checks"][1]["detail"]),
        ]
    )
    with provider.use_model(model):
        body = ask(client, login(client, admin), "what's waiting?", assistant="batching").json()
    assert [x["tool"] for x in body["actions"]] == ["batching_preview", "check_batch"]
    assert body["answer"] == "1 orders; a trip can carry at most 3 (a batch needs at least 2)."
    assert str(a.id) not in json.dumps(model.requests[1].outputs())  # refs, not ids


def test_making_a_batch_waits_for_the_admin_then_runs_once(client, db, admin, ready, rider):
    waiting_mode()
    big_bag(db, rider)
    a, b = ready(A), ready(B)
    refs = ["#" + str(a.id)[:8], "#" + str(b.id)[:8]]
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("create_batch", orders=refs, reason="They're neighbours")])):
        body = ask(client, h, "send these two together", assistant="batching").json()
    [pending] = body["pending"]
    assert pending["action"] == "create_batch"
    assert pending["summary"].startswith(f"Send {refs[0]}, {refs[1]} from Sharma Dhaba out as one trip, in that order?")
    assert pending["summary"].endswith('Reason: "They\'re neighbours"')
    assert db.query(DeliveryBatch).count() == 0

    go_online(db, rider)
    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])):
        r = client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h)
    assert r.json()["answer"] == "Batched. Dispatch is offering the trip to a free rider."
    db.expire_all()
    [batch] = db.query(DeliveryBatch).all()
    assert {o.order_id for o in db.query(DeliveryBatchOrder).filter_by(batch_id=batch.id)} == {a.id, b.id}
    assert db.query(RiderAssignment).filter_by(batch_id=batch.id, rider_id=rider.id).count() == 1
    assert (
        client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h).status_code == 409
    )
    row = db.execute(select(AIApproval)).scalar_one()
    assert (row.status, row.entity_type, row.entity_id) == ("EXECUTED", "order_group", group_id([a.id, b.id]))


def test_if_an_order_moves_on_while_the_admin_decides_nothing_is_batched(client, db, admin, ready):
    waiting_mode()
    a, b = ready(A), ready(B)
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("create_batch", orders=[str(a.id), str(b.id)], reason="pair")])):
        pending = ask(client, h, "pair them", assistant="batching").json()["pending"][0]
    dispatcher.run(db, no_wait=True)  # meanwhile, an admin's "dispatch now" batches them
    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["message"])])):
        body = client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h).json()
    assert "already in a batch" in body["answer"]
    assert db.execute(select(AIApproval)).scalar_one().status == "FAILED"


def test_dispatch_now_after_the_admin_confirms(client, db, admin, ready):
    waiting_mode()
    ready(A)
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("dispatch_now", reason="Lunch rush")])):
        pending = ask(client, h, "dispatch now", assistant="batching").json()["pending"][0]
    assert pending["summary"] == (
        "Run dispatch now, without waiting for batch partners? 1 READY order would go out as 1 trip, "
        'offered to free riders. Reason: "Lunch rush"'
    )
    assert db.query(DeliveryBatch).count() == 0
    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])):
        body = client.post(f"/api/v1/ai/confirmations/{pending['id']}", json={"approve": True}, headers=h).json()
    assert body["answer"] == "Done: 1 new trip, 0 offers sent to riders."
    db.expire_all()
    assert db.query(DeliveryBatch).count() == 1


def test_create_batch_never_runs_without_the_servers_approval_record(db, admin, ready):
    waiting_mode()
    a, b = ready(A), ready(B)
    args = json.dumps({"orders": [str(a.id), str(b.id)], "reason": "pair"})

    def invoke(approved):
        ctx = AIContext(user_id=admin.id, role=Role.ADMIN, conversation_id=None, run_id=None, approved=approved)
        tool_ctx = ToolContext(context=ctx, tool_name="create_batch", tool_call_id="c1", tool_arguments=args)
        return json.loads(asyncio.run(create_batch.on_invoke_tool(tool_ctx, args)))

    assert invoke(None)["error"] == "rejected"
    assert invoke(Approved("create_batch", group_id([a.id])))["error"] == "rejected"  # a different group
    db.expire_all()
    assert db.query(DeliveryBatch).count() == 0
    assert invoke(Approved("create_batch", group_id([b.id, a.id])))["data"]["outcome"] == "batched"


def test_only_admins_see_batching(client, db, admin, owner, customer, rider):
    assert client.get("/api/v1/ai/insights/batching", headers=login(client, admin)).status_code == 200
    for someone in (owner, customer, rider):
        h = login(client, someone)
        assert client.get("/api/v1/ai/insights/batching", headers=h).status_code == 403
        ids = [a["id"] for a in client.get("/api/v1/ai/status", headers=h).json()["assistants"]]
        assert "batching" not in ids


def test_an_order_not_ready_yet_cant_be_batched(db, restaurant, dish, owner, make_user):
    from app.modules.orders.service import place_order
    from app.modules.payments.schema import SimulatedOutcome
    from app.modules.payments.service import pay
    from tests.helpers import order_payload

    who = make_user()
    o = place_order(db, order_payload(restaurant, (dish, 1)), who)
    pay(db, o.id, f"k-{o.id}", SimulatedOutcome.success, who)
    change_status(db, o.id, S.ACCEPTED, owner)
    _, problems = batch_plan.check(db, [o.id])
    assert problems == [f"#{str(o.id)[:8]} isn't ready yet (accepted)."]
    assert db.get(Order, o.id).status is S.ACCEPTED
