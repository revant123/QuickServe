"""Phase 3: the rider exceptions report and the Rider Operations assistant.

Covers the phase's "done when": stale GPS and unassigned orders are reported,
nothing is ever penalised automatically, and an approved action runs once.
Places and the on_trip fixture come from test_tracking.py: one READY order
from Sharma Dhaba (Sector 17) to A, about 1 km away.
"""

import asyncio
import json

import pytest
from agents.tool_context import ToolContext
from sqlalchemy import func, select

from app.modules.ai import provider
from app.modules.ai.context import AIContext, Approved
from app.modules.ai.guardrails import (
    UNVERIFIED_REPLY_ADMIN,
    ungrounded_amounts,
    ungrounded_minutes,
    ungrounded_percents,
)
from app.modules.ai.model import AIApproval, AIToolCall
from app.modules.ai.tools.rider_tools import request_rider_suspension
from app.modules.delivery import dispatcher, ops_report, riders
from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    RiderAccountStatus,
    RiderAlert,
    RiderAssignment,
    RiderProfile,
    RiderStatusChange,
)
from app.modules.delivery.rider_accounts import change_status as change_rider_status
from app.modules.delivery.rider_admin_schema import StatusAction
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status
from app.modules.users.model import Role
from tests import test_tracking
from tests.ai_fake import ScriptedModel, call, say
from tests.helpers import go_online
from tests.test_ai_order_support import ask, login

A, sql = test_tracking.A, test_tracking.sql
dish, ready, on_trip = test_tracking.dish, test_tracking.ready, test_tracking.on_trip  # the same fixtures


def profile(db, user) -> RiderProfile:
    return db.get(RiderProfile, user.id, populate_existing=True)


def count(db, model) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


def rows(db, model, *where):
    db.expire_all()
    return list(db.execute(select(model).where(*where)).scalars())


def confirm(client, headers, approval_id, approve=True):
    return client.post(f"/api/v1/ai/confirmations/{approval_id}", json={"approve": approve}, headers=headers)


def ops(client, headers, message, conversation_id=None):
    return ask(client, headers, message, conversation_id, assistant="rider_ops")


def app_quiet(db, minutes: int) -> None:
    """The rider's app last reported `minutes` ago, from an unknown place (no estimate possible)."""
    sql(
        db,
        f"UPDATE rider_profiles SET last_seen_at = now() - interval '{minutes} minutes', "
        "latitude = NULL, longitude = NULL",
    )


def ready_since(db, minutes: int) -> None:
    sql(
        db,
        f"UPDATE order_status_events SET created_at = now() - interval '{minutes} minutes' WHERE to_status = 'READY'",
    )


# ---------- The exceptions report (no AI involved) ----------


def test_a_rider_whose_app_went_quiet_on_a_delivery_is_reported(db, on_trip, rider):
    app_quiet(db, 7)
    report = ops_report.build(db)
    [quiet] = report.app_not_reporting
    assert (quiet.rider_code, quiet.minutes_since_update, quiet.restaurant, quiet.picked_up, quiet.stops_left) == (
        profile(db, rider).rider_code,
        7,
        "Sharma Dhaba",
        False,
        1,
    )
    assert report.riders_on_delivery == 1
    assert report.thresholds["app_not_reporting_after_minutes"] == 5

    app_quiet(db, 2)  # heard from two minutes ago: under the threshold, not an exception
    assert ops_report.build(db).app_not_reporting == []


def test_a_trip_past_its_promise_is_reported_with_minutes_from_code(db, on_trip, rider):
    app_quiet(db, 1)  # no location: no estimate, so "late by" is measured from now
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '12 minutes'")
    [late] = ops_report.build(db).running_late
    assert (late.name, late.late_by_minutes, late.already_late, late.stops_left) == (rider.name, 12, True, 1)


def test_ready_orders_waiting_for_a_rider_say_how_far_dispatch_got(db, ready, rider, make_user):
    order = ready(A)  # no rider online: batched at once (legacy settings), offered to nobody
    ready_since(db, 8)
    report = ops_report.build(db)
    [waiting] = report.waiting_for_rider
    assert (waiting.order_id, waiting.waiting_minutes, waiting.stage, waiting.turned_down_by) == (
        order.id,
        8,
        "looking_for_rider",
        0,
    )
    assert (report.riders_free, report.waiting_for_rider_total, report.needs_attention) == (0, 1, 1)

    go_online(db, rider)
    dispatcher.run(db)
    assert ops_report.build(db).waiting_for_rider[0].stage == "offered"
    offer = riders.my_day(db, rider).offer
    dispatcher.reject(db, offer.assignment_id, rider, "Too far")
    waiting = ops_report.build(db).waiting_for_rider[0]
    assert (waiting.stage, waiting.turned_down_by) == ("looking_for_rider", 1)

    fresh = ready(A)  # READY just now: not yet worth an admin's attention
    assert fresh.id not in {w.order_id for w in ops_report.build(db).waiting_for_rider}


def test_the_report_changes_nothing(db, on_trip, rider):
    """No automatic penalty: reading what's wrong never suspends, reassigns or alerts."""
    app_quiet(db, 30)
    sql(db, "UPDATE delivery_batches SET deliver_by = now() - interval '40 minutes'")
    before = [count(db, m) for m in (RiderAlert, RiderStatusChange, RiderAssignment, AIApproval)]
    report = ops_report.build(db)
    assert report.app_not_reporting and report.running_late
    assert [count(db, m) for m in (RiderAlert, RiderStatusChange, RiderAssignment, AIApproval)] == before
    assert profile(db, rider).account_status is RiderAccountStatus.ACTIVE
    assert db.get(Order, on_trip.id, populate_existing=True).rider_id == rider.id


def test_only_admins_see_the_report_and_it_needs_no_ai_key(client, db, admin, customer, rider, owner):
    r = client.get("/api/v1/ai/insights/riders", headers=login(client, admin))
    assert r.status_code == 200, r.text
    assert r.json()["needs_attention"] == 0
    for someone in (customer, rider, owner):
        assert client.get("/api/v1/ai/insights/riders", headers=login(client, someone)).status_code == 403


# ---------- The assistant: reading ----------


def test_admin_asks_what_needs_attention(client, db, admin, on_trip, rider):
    app_quiet(db, 7)
    code = profile(db, rider).rider_code
    model = ScriptedModel(
        [
            call("rider_exceptions"),
            lambda seen: say(
                f"{seen.last_output()['data']['app_not_reporting'][0]['name']} ({code}): the app hasn't reported for "
                f"{seen.last_output()['data']['app_not_reporting'][0]['minutes_since_update']} min. "
                "It could be a flat battery; try calling them."
            ),
        ]
    )
    with provider.use_model(model):
        r = ops(client, login(client, admin), "Anything need attention?")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "answered"
    assert body["answer"].startswith(f"{rider.name} ({code}): the app hasn't reported for 7 min.")
    assert [(a["tool"], a["status"]) for a in body["actions"]] == [("rider_exceptions", "ok")]
    # The model gets minutes, not clock times or anyone's location.
    sent = json.dumps(model.requests[1].outputs())
    for key in ("latitude", "longitude", "location", "promised_by", "generated_at"):
        assert key not in sent


def test_rider_details_and_search_leave_out_locations_and_comments(client, db, admin, on_trip, rider):
    code = profile(db, rider).rider_code
    model = ScriptedModel(
        [
            call("find_riders", query=rider.name),
            call("rider_details", rider=code.lower()),  # any case works
            say("Done."),
        ]
    )
    with provider.use_model(model):
        r = ops(client, login(client, admin), f"Tell me about {rider.name}")
    assert r.status_code == 200, r.text
    found, details = model.requests[2].outputs()
    assert [x["rider_code"] for x in found["data"]["riders"]] == [code]
    d = details["data"]
    assert (d["account_status"], d["current_trip"]["restaurant"], d["current_trip"]["picked_up"]) == (
        "ACTIVE",
        "Sharma Dhaba",
        False,
    )
    assert "latitude" not in json.dumps(details) and "comment" not in json.dumps(details)
    # Ids only in the audit record: never the search text (it may be a name).
    calls = {c.tool: c.arguments for c in rows(db, AIToolCall)}
    assert calls == {"find_riders": {}, "rider_details": {"rider": code.lower()}}


def test_a_bad_or_unknown_rider_reference(client, db, admin):
    model = ScriptedModel([call("rider_details", rider="Ravi"), call("rider_details", rider="QSR-9999"), say("?")])
    with provider.use_model(model):
        r = ops(client, login(client, admin), "Ravi?")
    assert [a["status"] for a in r.json()["actions"]] == ["invalid_arguments", "not_found"]


def test_only_admins_can_use_rider_operations(client, db, admin, customer, rider, owner):
    assert "rider_ops" in [
        a["id"] for a in client.get("/api/v1/ai/status", headers=login(client, admin)).json()["assistants"]
    ]
    for someone in (customer, rider, owner):
        h = login(client, someone)
        assert "rider_ops" not in [a["id"] for a in client.get("/api/v1/ai/status", headers=h).json()["assistants"]]
        with provider.use_model(ScriptedModel([call("rider_exceptions"), say("x")])):
            assert ops(client, h, "who is online?").status_code == 403


def test_minutes_the_tools_never_said_are_blocked(client, db, admin, on_trip):
    app_quiet(db, 7)
    model = ScriptedModel([call("rider_exceptions"), say("One rider's app has been silent for 25 minutes.")])
    with provider.use_model(model):
        body = ops(client, login(client, admin), "status?").json()
    assert (body["outcome"], body["answer"]) == ("output_blocked", UNVERIFIED_REPLY_ADMIN)


def test_the_minutes_check():
    facts = ['{"late_by_minutes": 12, "minutes_since_update": 7}']
    assert ungrounded_minutes("12 min late; silent for 7 minutes; a 12-minute delay", facts) == []
    assert ungrounded_minutes("about 15 mins late", facts) == ["15"]


def test_digits_in_ids_dates_and_times_dont_ground_a_number():
    """Found when CI on main failed at random: the order id in a tool result
    happened to contain "-4a25-", so an invented "25 minutes" looked grounded."""
    facts = [
        '{"data": {"order_id": "3f25a7c0-1b2c-4d25-8e9f-0a1b2c3d4e5f", "ref": "#3f25a7c0",'
        ' "placed_at": "2026-12-05 12:25:41.123+00:00", "eta": "12:40 PM", "when": "05 Dec, 12:40 PM",'
        ' "late_by_minutes": 7, "total": "₹318.50", "share": 33.3}}'
    ]
    assert ungrounded_minutes("silent for 25 minutes; 40 min; 5 min; 12 min; 7 min late", facts) == [
        "25",
        "40",
        "5",
        "12",
    ]
    assert ungrounded_amounts("₹318.50, not ₹25", facts) == ["25"]
    assert ungrounded_percents("33.3%, not 41%", facts) == ["41"]


# ---------- The assistant: suspending (always the admin's call) ----------


REASON = "Restaurant reported three no-shows today"


def test_suspension_waits_for_the_admin_then_runs_once(client, db, admin, rider):
    code = profile(db, rider).rider_code
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("request_rider_suspension", rider=code, reason=REASON)])):
        body = ops(client, h, f"Suspend {code}: {REASON}").json()
    assert body["outcome"] == "needs_confirmation"
    [pending] = body["pending"]
    assert pending["action"] == "suspend_rider"
    assert pending["summary"] == (
        f"Suspend {rider.name} ({code})? They won't get new delivery offers until an admin reactivates them. "
        f'Reason recorded: "{REASON}"'
    )
    # Nothing has happened: the model asked, the backend waits for the admin.
    assert profile(db, rider).account_status is RiderAccountStatus.ACTIVE
    [row] = rows(db, AIApproval)
    assert (row.kind, row.status, row.entity_type, row.entity_id, row.arguments) == (
        "confirmation",
        "PENDING",
        "rider",
        rider.id,
        {"rider_id": str(rider.id)},
    )

    model = ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])
    with provider.use_model(model):
        r = confirm(client, h, pending["id"])
    assert r.status_code == 200, r.text
    assert r.json()["answer"].startswith("Suspended. They get no new offers.")
    assert profile(db, rider).account_status is RiderAccountStatus.SUSPENDED
    [change] = rows(db, RiderStatusChange, RiderStatusChange.to_status == RiderAccountStatus.SUSPENDED)
    assert (change.reason, change.changed_by) == (f"{REASON} (via the AI assistant)", admin.id)
    [row] = rows(db, AIApproval)
    assert (row.status, row.decided_by, row.run_state) == ("EXECUTED", admin.id, None)

    # A second click, or a replayed request, does nothing.
    assert confirm(client, h, pending["id"]).status_code == 409
    assert len(rows(db, RiderStatusChange, RiderStatusChange.to_status == RiderAccountStatus.SUSPENDED)) == 1


def test_declining_changes_nothing(client, db, admin, rider):
    code = profile(db, rider).rider_code
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("request_rider_suspension", rider=code, reason=REASON)])):
        pending = ops(client, h, f"suspend {code}").json()["pending"][0]
    model = ScriptedModel([say("OK, I haven't suspended them.")])
    with provider.use_model(model):
        assert confirm(client, h, pending["id"], approve=False).status_code == 200
    assert model.requests[0].items[-1]["output"] == "They chose not to go ahead, so nothing was done."
    assert profile(db, rider).account_status is RiderAccountStatus.ACTIVE
    assert rows(db, AIApproval)[0].status == "REJECTED"


def test_suspending_a_rider_who_is_already_suspended_doesnt_ask(client, db, admin, rider, make_user):
    other_admin = make_user(Role.ADMIN)
    change_rider_status(db, rider.id, StatusAction.SUSPEND, "Suspended by hand", other_admin)
    code = profile(db, rider).rider_code
    model = ScriptedModel(
        [call("request_rider_suspension", rider=code, reason=REASON), lambda seen: say(seen.last_output()["message"])]
    )
    with provider.use_model(model):
        body = ops(client, login(client, admin), f"suspend {code}").json()
    assert body["outcome"] == "answered"
    assert body["answer"] == f"{rider.name} ({code}) can't be suspended: their account is suspended."
    assert [a["status"] for a in body["actions"]] == ["rejected"]
    assert rows(db, AIApproval) == []


def test_the_tool_never_acts_without_the_servers_approval_record(db, admin, rider):
    """Defence in depth: even if the SDK ran the tool without pausing (a bug, a
    misconfiguration), it refuses unless the server recorded this exact approval."""
    code = profile(db, rider).rider_code
    args = json.dumps({"rider": code, "reason": REASON})

    def invoke(approved):
        ctx = AIContext(user_id=admin.id, role=Role.ADMIN, conversation_id=None, run_id=None, approved=approved)
        return asyncio.run(
            request_rider_suspension.on_invoke_tool(
                ToolContext(context=ctx, tool_name="request_rider_suspension", tool_call_id="c1", tool_arguments=args),
                args,
            )
        )

    out = json.loads(invoke(None))
    assert out["error"] == "rejected" and "confirmation" in out["message"]
    out = json.loads(invoke(Approved("suspend_rider", admin.id)))  # approved for someone else
    assert out["error"] == "rejected"
    assert profile(db, rider).account_status is RiderAccountStatus.ACTIVE

    out = json.loads(invoke(Approved("suspend_rider", rider.id)))
    assert out["data"]["outcome"] == "suspended"


# ---------- The assistant: taking a trip back ----------


def test_taking_a_trip_back_before_pickup_offers_it_to_someone_else(client, db, admin, on_trip, rider, make_user):
    other = make_user(Role.RIDER)
    go_online(db, other)
    code = profile(db, rider).rider_code
    h = login(client, admin)
    with provider.use_model(
        ScriptedModel([call("request_trip_reassignment", rider=code, reason="Phone is off, can't reach them")])
    ):
        body = ops(client, h, f"Give {code}'s trip to someone else, their phone is off").json()
    [pending] = body["pending"]
    assert pending["summary"] == (
        f"Take the trip from Sharma Dhaba (1 order, food still at the restaurant) away from {rider.name} ({code}) "
        f"and offer it to another rider? {rider.name} won't be offered it again. "
        'Reason recorded: "Phone is off, can\'t reach them"'
    )
    assert db.get(Order, on_trip.id, populate_existing=True).rider_id == rider.id  # not yet

    with provider.use_model(ScriptedModel([lambda seen: say(seen.last_output()["data"]["message"])])):
        r = confirm(client, h, pending["id"])
    assert r.json()["answer"] == "Taken back. Dispatch is offering the trip to the next free rider."
    order = db.get(Order, on_trip.id, populate_existing=True)
    assert order.rider_id is None and order.status is S.READY
    [mine] = rows(db, RiderAssignment, RiderAssignment.rider_id == rider.id)
    assert (mine.status, mine.reason) == (
        AssignmentStatus.CANCELLED,
        "Taken back by an admin: Phone is off, can't reach them (via the AI assistant)",
    )
    [theirs] = rows(db, RiderAssignment, RiderAssignment.rider_id == other.id)
    assert theirs.status is AssignmentStatus.OFFERED and theirs.batch_id == mine.batch_id
    assert rows(db, AIApproval)[0].status == "EXECUTED"


def test_a_trip_that_was_picked_up_cant_be_taken_back(client, db, admin, on_trip, rider):
    change_status(db, on_trip.id, S.OUT_FOR_DELIVERY, rider)
    code = profile(db, rider).rider_code
    model = ScriptedModel(
        [
            call("request_trip_reassignment", rider=code, reason="Too slow"),
            lambda seen: say(seen.last_output()["message"]),
        ]
    )
    with provider.use_model(model):
        body = ops(client, login(client, admin), f"reassign {code}").json()
    assert body["outcome"] == "answered" and "already picked up" in body["answer"]
    assert rows(db, AIApproval) == []
    assert db.get(Order, on_trip.id, populate_existing=True).rider_id == rider.id


def test_if_the_food_is_picked_up_while_the_admin_decides_nothing_moves(client, db, admin, on_trip, rider):
    code = profile(db, rider).rider_code
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("request_trip_reassignment", rider=code, reason="Not moving")])):
        pending = ops(client, h, f"reassign {code}").json()["pending"][0]
    change_status(db, on_trip.id, S.OUT_FOR_DELIVERY, rider)  # meanwhile, the rider picks it up

    model = ScriptedModel([lambda seen: say(seen.last_output()["message"])])
    with provider.use_model(model):
        body = confirm(client, h, pending["id"]).json()
    assert "already picked up" in body["answer"]
    [row] = rows(db, AIApproval)
    assert row.status == "FAILED" and "already picked up" in row.result
    [mine] = rows(db, RiderAssignment, RiderAssignment.rider_id == rider.id)
    assert mine.status is AssignmentStatus.ACCEPTED
    assert db.get(DeliveryBatch, mine.batch_id).status is BatchStatus.ASSIGNED


def test_take_back_needs_a_trip(db, admin, rider):
    from app.core.exceptions import Conflict

    with pytest.raises(Conflict, match="no trip in hand"):
        dispatcher.take_back(db, rider.id, admin, "Testing")


# ---------- The audit list ----------


def test_admins_see_every_action_asked_for_through_the_assistant(client, db, admin, customer, rider):
    code = profile(db, rider).rider_code
    h = login(client, admin)
    with provider.use_model(ScriptedModel([call("request_rider_suspension", rider=code, reason=REASON)])):
        pending = ops(client, h, f"suspend {code}").json()["pending"][0]
    with provider.use_model(ScriptedModel([say("Suspended.")])):
        confirm(client, h, pending["id"])

    r = client.get("/api/v1/ai/actions", headers=h)
    assert r.status_code == 200, r.text
    [action] = r.json()
    assert (action["action"], action["status"], action["requester_name"], action["reason"], action["entity_id"]) == (
        "suspend_rider",
        "EXECUTED",
        admin.name,
        REASON,
        str(rider.id),
    )
    assert action["summary"] == pending["summary"]
    assert client.get("/api/v1/ai/actions", headers=login(client, customer)).status_code == 403
