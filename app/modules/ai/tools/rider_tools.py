"""Rider Operations tools (admins only).

Read tools summarise what the tracking and rider modules already know, with
every number computed in code. No tool returns a location: the assistant
doesn't need one to help, and the Live tracking page shows the map.

Two action tools ask for something to change (rider_actions.py has the
rules). Each pauses for the admin's confirmation when the action is possible;
when it isn't, the tool says why without pausing. After a yes, the tool acts
only if the server's approval record matches this exact action and rider
(AIContext.take_approval), so a model or SDK mistake can't skip the person.
"""

import asyncio
from typing import Annotated, Literal

from agents import RunContextWrapper, function_tool
from pydantic import Field

from app.core.exceptions import Conflict, NotFound
from app.database.session import SessionLocal
from app.modules.ai import rider_actions
from app.modules.ai.context import AIContext, Confirmation
from app.modules.ai.tools.runner import ToolArgumentError, run_tool
from app.modules.delivery import ops_report, rider_accounts, rider_reviews, tracking
from app.modules.delivery.model import AlertKind
from app.modules.delivery.rider_admin_schema import DirectorySort
from app.modules.menu.repository import db_now
from app.modules.users.model import Role, User

ADMIN = {Role.ADMIN}
Kind = Literal["ROUTE_DEVIATION", "LONG_STOP", "GPS_LOST", "DELAYED", "COMPLETED_FAR"]


def _find(db, ref: str):
    try:
        return rider_actions.find(db, ref)
    except rider_actions.BadReference as exc:
        raise ToolArgumentError(str(exc)) from None


def _minutes_ago(now, then) -> int | None:
    return ops_report.whole_minutes(now - then) if then else None


@function_tool
async def rider_exceptions(wrapper: RunContextWrapper[AIContext]) -> str:
    """What needs attention right now: riders whose app stopped reporting during a
    delivery, trips running late, READY orders waiting too long for a rider, and open
    alert counts. Start here for "what's going on?" or "any problems?".
    """

    def work(db, user: User):
        # Without the timestamps: the model needs the minutes (already worked out), not clock times.
        return ops_report.build(db).model_dump(
            mode="json", exclude={"generated_at": True, "running_late": {"__all__": {"promised_by"}}}
        )

    return await run_tool(wrapper, "rider_exceptions", "Checked what needs attention", ADMIN, work)


@function_tool
async def list_active_riders(wrapper: RunContextWrapper[AIContext], only_on_delivery: bool = False) -> str:
    """Riders on shift now (online and seen recently) or carrying a delivery, with
    their trip, how long since their app last reported, and open alerts.

    Args:
        only_on_delivery: Only riders who are carrying a delivery.
    """

    def work(db, user: User):
        now = db_now(db)
        rows = []
        for t in tracking.active_riders(db):
            if only_on_delivery and t.trip is None:
                continue
            trip = t.trip
            rows.append(
                {
                    "rider_code": t.rider_code,
                    "name": t.name,
                    "is_demo_fleet": t.is_demo_fleet,
                    "online": t.is_online,
                    "minutes_since_app_reported": round(t.seconds_since_update / 60)
                    if t.seconds_since_update is not None
                    else None,
                    "app_not_reporting": t.tracking_lost,
                    "open_alerts": t.open_alerts,
                    "trip": None
                    if trip is None
                    else {
                        "restaurant": trip.restaurant,
                        "picked_up": trip.picked_up,
                        "stops_left": sum(s.status.value != "DELIVERED" for s in trip.stops),
                        "late_by_minutes": ops_report.late_by_minutes(trip, now),
                    },
                }
            )
        return {"riders": rows[:30], "total": len(rows)}

    return await run_tool(
        wrapper, "list_active_riders", "Listed riders on shift", ADMIN, work, {"only_on_delivery": only_on_delivery}
    )


@function_tool
async def find_riders(wrapper: RunContextWrapper[AIContext], query: Annotated[str, Field(max_length=100)]) -> str:
    """Find riders by name or rider code (QSR-1001). Returns up to 8 matches with their
    account status, availability and rating.

    Args:
        query: A name, part of a name, or a rider code.
    """

    def work(db, user: User):
        if len(query.strip()) < 2:
            raise ToolArgumentError("Give at least two letters of the name, or the rider code.")
        page = rider_accounts.directory(db, query.strip(), None, None, None, DirectorySort.NAME, False, 1, 8)
        return {
            "riders": [
                {
                    "rider_code": r.rider_code,
                    "name": r.name,
                    "account_status": r.account_status.value,
                    "availability": r.availability.value,
                    "rating": r.rating_avg,
                    "rating_count": r.rating_count,
                    "completed_deliveries": r.completed_deliveries,
                    "is_demo_fleet": r.is_demo_fleet,
                }
                for r in page.items
            ],
            "total": page.total,
        }

    # The query may be a name: not logged.
    return await run_tool(wrapper, "find_riders", "Searched riders", ADMIN, work)


@function_tool
async def rider_details(wrapper: RunContextWrapper[AIContext], rider: Annotated[str, Field(max_length=60)]) -> str:
    """One rider in depth: account and verification status, rating and complaints,
    deliveries, the latest status change, their current trip, and open alerts.

    Args:
        rider: The rider code (QSR-1001), from find_riders or another tool.
    """

    def work(db, user: User):
        u, profile = _find(db, rider)
        now = db_now(db)
        detail = rider_accounts.detail(db, u.id)
        reviews = rider_reviews.rider_reviews(db, u.id, page_size=1)
        track = tracking.rider_track(db, u.id)
        last = detail.status_history[0] if detail.status_history else None
        trip = track.trip
        return {
            "rider_code": detail.rider_code,
            "name": detail.name,
            "is_demo_fleet": detail.is_demo_fleet,
            "account_status": detail.account_status.value,
            "verification_status": detail.verification_status.value,
            "availability": detail.availability.value,
            "rating": reviews.summary.rating,
            "rating_count": reviews.summary.rating_count,
            "complaints_ever": reviews.summary.complaints,
            "open_reports": reviews.summary.open_reports,
            # Stars and the category the customer chose; comments stay on the Riders page.
            "recent_low_ratings": [
                {"stars": r.rating, "problem": r.problem_category.value if r.problem_category else None}
                for r in reviews.recent_negative
            ],
            "deliveries": {
                "total": detail.total_deliveries,
                "completed": detail.completed_deliveries,
                "cancelled_or_rejected": detail.cancelled_deliveries,
            },
            "last_status_change": None
            if last is None
            else {
                "to": last.to_status.value,
                "reason": last.reason,
                "by": last.changed_by,
                "days_ago": (now - last.created_at).days,
            },
            "minutes_since_app_reported": round(track.seconds_since_update / 60)
            if track.seconds_since_update is not None
            else None,
            "app_not_reporting": track.tracking_lost,
            "current_trip": None
            if trip is None
            else {
                "restaurant": trip.restaurant,
                "picked_up": trip.picked_up,
                "stops_left": sum(s.status.value != "DELIVERED" for s in trip.stops),
                "late_by_minutes": ops_report.late_by_minutes(trip, now),
            },
            "open_alerts": [
                {
                    "kind": a.kind.value,
                    "summary": a.summary,
                    "still_happening": a.still_happening,
                    "minutes_ago": _minutes_ago(now, a.first_seen_at),
                }
                for a in track.alerts
                if a.status in tracking.OPEN
            ],
        }

    return await run_tool(wrapper, "rider_details", "Looked up the rider", ADMIN, work, {"rider": rider[:20]})


@function_tool
async def rider_alerts(
    wrapper: RunContextWrapper[AIContext], rider: str | None = None, kind: Kind | None = None
) -> str:
    """Open alerts (not yet resolved or dismissed), newest first, optionally for one
    rider or one kind. Alerts are signals to look into, not proof of anything.

    Args:
        rider: Only this rider (their code, QSR-1001).
        kind: Only this kind of alert.
    """

    def work(db, user: User):
        rider_id = _find(db, rider)[0].id if rider else None
        now = db_now(db)
        page = tracking.alert_page(db, kind=AlertKind(kind) if kind else None, rider_id=rider_id, page_size=10)
        return {
            "alerts": [
                {
                    "rider_code": a.rider_code,
                    "rider": a.rider_name,
                    "kind": a.kind.value,
                    "status": a.status.value,
                    "summary": a.summary,
                    "still_happening": a.still_happening,
                    "minutes_ago": _minutes_ago(now, a.first_seen_at),
                }
                for a in page.items
            ],
            "total": page.total,
        }

    return await run_tool(
        wrapper, "rider_alerts", "Checked open alerts", ADMIN, work, {"rider": (rider or "")[:20], "kind": kind}
    )


# ---------- actions: always confirmed by the admin ----------


def _needs_ok(action: str):
    async def check(wrapper: RunContextWrapper[AIContext], params: dict, call_id: str) -> bool:
        ctx = wrapper.context
        if ctx.role is not Role.ADMIN:
            return False  # the tool itself refuses other roles

        def possible() -> bool:
            with SessionLocal() as db:
                try:
                    user, profile = rider_actions.find(db, str(params.get("rider") or ""))
                except (rider_actions.BadReference, NotFound):
                    return False  # the tool will say so; nothing to confirm
                return rider_actions.why_not(db, action, user, profile) is None

        return await asyncio.to_thread(possible)

    return check


def describe(db, user: User, tool: str, args: dict) -> Confirmation:
    action = rider_actions.REASSIGN if tool == "request_trip_reassignment" else rider_actions.SUSPEND
    rider_user, profile = rider_actions.find(db, args["rider"])
    return Confirmation(
        action=action,
        entity_type="rider",
        entity_id=rider_user.id,
        summary=rider_actions.describe(db, action, rider_user, profile, str(args.get("reason", "")).strip()),
        arguments={"rider_id": str(rider_user.id)},
    )


def _act(action: str, tool: str, label: str):
    async def body(wrapper: RunContextWrapper[AIContext], rider: str, reason: str) -> str:
        ctx = wrapper.context

        def work(db, admin: User):
            if len(reason.strip()) < 5:
                raise ToolArgumentError("Ask the admin for the reason first; it's recorded with the change.")
            rider_user, profile = _find(db, rider)
            approved = ctx.take_approval(action, rider_user.id)
            why = rider_actions.why_not(db, action, rider_user, profile)
            if why:
                raise Conflict(why)
            if not approved:
                # Only reachable if the SDK ran the tool without the pause it asked for.
                raise Conflict("This needs the admin's confirmation in the app first. Ask again.")
            return rider_actions.carry_out(db, action, rider_user.id, admin, reason.strip())

        return await run_tool(wrapper, tool, label, ADMIN, work, {"rider": rider[:20]})

    return body


@function_tool(needs_approval=_needs_ok(rider_actions.REASSIGN))
async def request_trip_reassignment(
    wrapper: RunContextWrapper[AIContext],
    rider: Annotated[str, Field(max_length=60)],
    reason: Annotated[str, Field(max_length=200)],
) -> str:
    """Take a rider's current trip back and let dispatch offer it to another rider.
    Only before pickup (once the food is on the bike, it has to be delivered). Use it
    only when the admin asks for it. The admin confirms in the app before anything
    happens; you don't need to ask "are you sure?" yourself.

    Args:
        rider: The rider code (QSR-1001).
        reason: The admin's reason, briefly. It's recorded.
    """
    return await _act(rider_actions.REASSIGN, "request_trip_reassignment", "Asked to reassign the trip")(
        wrapper, rider, reason
    )


@function_tool(needs_approval=_needs_ok(rider_actions.SUSPEND))
async def request_rider_suspension(
    wrapper: RunContextWrapper[AIContext],
    rider: Annotated[str, Field(max_length=60)],
    reason: Annotated[str, Field(max_length=200)],
) -> str:
    """Suspend a rider: no new delivery offers until an admin reactivates them; a trip
    already in hand is finished. Use it only when the admin explicitly asks to suspend
    this rider, never because of alerts alone. The admin confirms in the app first.

    Args:
        rider: The rider code (QSR-1001).
        reason: The admin's reason, briefly. It's recorded in the rider's history.
    """
    return await _act(rider_actions.SUSPEND, "request_rider_suspension", "Asked to suspend the rider")(
        wrapper, rider, reason
    )


RIDER_TOOLS = [
    rider_exceptions,
    list_active_riders,
    find_riders,
    rider_details,
    rider_alerts,
    request_trip_reassignment,
    request_rider_suspension,
]
CONFIRMABLE = {"request_trip_reassignment": describe, "request_rider_suspension": describe}
