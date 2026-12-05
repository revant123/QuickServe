"""Batching tools (admins only), on the real planner.

The read tools run the same code as dispatch, without writing anything
(delivery/batch_plan.py): what's waiting, what the planner would group it
into, and a rule-by-rule check of any grouping the admin (or the model)
proposes. The model can suggest a grouping; only the planner's rules decide
whether it's allowed.

Two actions, each confirmed by the admin: make a checked grouping into a trip
(dispatcher.make_batch, which checks everything again under locks), and run
dispatch now without waiting for batch partners (the admin page's "dispatch
now"). Both act only on the server's approval record for that exact action.
"""

import asyncio
import re
import uuid
from typing import Annotated

from agents import RunContextWrapper, function_tool
from pydantic import Field
from sqlalchemy import String, cast, select

from app.core.exceptions import Conflict, NotFound
from app.database.session import SessionLocal
from app.modules.ai.context import AIContext, Confirmation
from app.modules.ai.tools.runner import ToolArgumentError, run_tool
from app.modules.ai.tools.store_tools import resolve_store
from app.modules.delivery import admin as delivery_admin
from app.modules.delivery import batch_plan, dispatcher
from app.modules.orders.model import Order, OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

ADMIN = {Role.ADMIN}
CREATE, DISPATCH = "create_batch", "dispatch_now"
# The approval record names one entity; a group of orders is named by its sorted ids.
_GROUP = uuid.UUID("6b1d4a52-50a5-4c55-9d38-6b0f8f3c2a11")
DISPATCH_ENTITY = uuid.uuid5(_GROUP, "dispatch-now")
OPEN = (OrderStatus.PAID, OrderStatus.ACCEPTED, OrderStatus.PREPARING, OrderStatus.READY)
Orders = Annotated[list[Annotated[str, Field(max_length=40)]], Field(min_length=1, max_length=6)]


def group_id(order_ids: list[uuid.UUID]) -> uuid.UUID:
    return uuid.uuid5(_GROUP, ",".join(sorted(str(i) for i in order_ids)))


def resolve_orders(db, refs: list[str]) -> list[uuid.UUID]:
    """Full ids, or the short refs the admin pages show (#1a2b3c4d), among open orders."""
    out: list[uuid.UUID] = []
    for ref in refs:
        r = ref.strip().lstrip("#").lower()
        try:
            out.append(uuid.UUID(r))
            continue
        except ValueError:
            pass
        if not re.fullmatch(r"[0-9a-f-]{6,36}", r):
            raise ToolArgumentError(f"'{ref}' isn't an order reference like #1a2b3c4d.")
        found = list(
            db.execute(
                select(Order.id).where(cast(Order.id, String).like(f"{r}%"), Order.status.in_(OPEN)).limit(2)
            ).scalars()
        )
        if not found:
            raise NotFound("Order not found")
        if len(found) > 1:
            raise ToolArgumentError(f"'{ref}' matches more than one order; use more characters.")
        out.append(found[0])
    if len(set(out)) != len(out):
        raise ToolArgumentError("The same order is listed twice.")
    return out


def _check_json(result, problems) -> dict:
    return {
        "possible": result.ok and not problems,
        "problems": problems,
        "checks": [{"rule": c.rule, "ok": c.ok, "detail": c.detail} for c in result.checks],
        "best_stop_order": [batch_plan.short(j.order_id) for j in result.best.jobs] if result.best else None,
    }


@function_tool
async def batching_preview(wrapper: RunContextWrapper[AIContext]) -> str:
    """What's waiting to go out: READY orders with no batch, the trips the planner would
    group them into right now (and whether dispatch sends each now or waits for a
    partner), batches waiting for a rider, free riders by bag size, and the batching
    settings (including whether rider capacity is enforced when orders are placed).
    """

    def work(db, user: User):
        data = batch_plan.preview(db).model_dump(mode="json", exclude={"generated_at"})
        for b in data["would_form"]:
            b.pop("order_ids")  # the refs are enough, and shorter
        for o in data["waiting_orders"]:
            o.pop("order_id")
        for b in data["pending_batches"]:
            b.pop("batch_id")
        return data

    return await run_tool(wrapper, "batching_preview", "Checked what's waiting to be batched", ADMIN, work)


@function_tool
async def check_batch(wrapper: RunContextWrapper[AIContext], orders: Orders) -> str:
    """Could these orders go out together as one trip right now? Checks every planner
    rule (one restaurant, bag size, how far apart the doors are, delivery windows,
    route length, every promise kept, extra wait) and says which pass and fail, with
    the numbers. Changes nothing.

    Args:
        orders: Order references (#1a2b3c4d) or ids, 2 to 6 of them.
    """

    def work(db, user: User):
        ids = resolve_orders(db, orders)
        return _check_json(*batch_plan.check(db, ids))

    return await run_tool(
        wrapper, "check_batch", "Checked a grouping against the rules", ADMIN, work, {"orders": len(orders)}
    )


@function_tool
async def kitchen_slots(wrapper: RunContextWrapper[AIContext], store: Annotated[str, Field(max_length=150)]) -> str:
    """A restaurant's kitchen limit for its next delivery slots: how many orders each
    slot takes, how many are booked, and whether it's closed. Kitchen capacity is
    checked when an order is placed, separately from rider supply.

    Args:
        store: The restaurant's name or id.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        slots = delivery_admin.list_slots(db, place.id)[:6]
        return {
            "store": place.name,
            "slots": [
                {"slot": s.label, "max_orders": s.max_orders, "booked": s.booked_orders, "closed": s.is_closed}
                for s in slots
            ],
        }

    return await run_tool(wrapper, "kitchen_slots", "Checked kitchen slots", ADMIN, work)


# ---------- actions ----------


def _needs_ok(action: str):
    async def check(wrapper: RunContextWrapper[AIContext], params: dict, call_id: str) -> bool:
        if wrapper.context.role is not Role.ADMIN:
            return False
        if action == DISPATCH:
            return True

        def possible() -> bool:
            with SessionLocal() as db:
                try:
                    result, problems = batch_plan.check(db, resolve_orders(db, list(params.get("orders") or [])))
                except Exception:
                    return False  # the tool will say what's wrong; nothing to confirm
                return result.ok and not problems

        return await asyncio.to_thread(possible)

    return check


def describe(db, user: User, tool: str, args: dict) -> Confirmation:
    reason = str(args.get("reason", "")).strip()
    if tool == "dispatch_now":
        p = batch_plan.preview(db)
        trips = len(p.would_form)
        return Confirmation(
            action=DISPATCH,
            entity_type="dispatch",
            entity_id=DISPATCH_ENTITY,
            summary=f"Run dispatch now, without waiting for batch partners? {len(p.waiting_orders)} READY order"
            f"{'' if len(p.waiting_orders) == 1 else 's'} would go out as {trips} trip{'' if trips == 1 else 's'}, "
            f'offered to free riders. Reason: "{reason}"',
            arguments={},
        )
    ids = resolve_orders(db, list(args["orders"]))
    result, _ = batch_plan.check(db, ids)
    best = result.best
    restaurant = db.get(Restaurant, db.get(Order, ids[0]).restaurant_id).name
    return Confirmation(
        action=CREATE,
        entity_type="order_group",
        entity_id=group_id(ids),
        summary=f"Send {', '.join(batch_plan.short(j.order_id) for j in best.jobs)} from {restaurant} out as one "
        f"trip, in that order? The route takes {best.route_minutes:.1f} min, every promise is kept, and nobody waits "
        f'more than {best.extra_minutes:.1f} min extra. It\'s offered to a rider straight away. Reason: "{reason}"',
        arguments={"order_ids": [str(i) for i in ids]},
    )


def _unapproved() -> Conflict:
    return Conflict("This needs the admin's yes in the app first. Ask again.")


@function_tool(needs_approval=_needs_ok(CREATE))
async def create_batch(
    wrapper: RunContextWrapper[AIContext], orders: Orders, reason: Annotated[str, Field(max_length=200)]
) -> str:
    """Send specific READY orders out together as one trip, offered to a rider straight
    away. Only a grouping that passes check_batch; it's checked again when it runs. Use
    it only when the admin asks. The admin confirms in the app first.

    Args:
        orders: Order references (#1a2b3c4d) or ids.
        reason: Why, briefly.
    """
    ctx = wrapper.context

    def work(db, admin: User):
        ids = resolve_orders(db, orders)
        approved = ctx.take_approval(CREATE, group_id(ids))
        result, problems = batch_plan.check(db, ids)
        if problems or not result.ok:
            raise Conflict((problems or [next(c.detail for c in result.checks if not c.ok)])[0])
        if not approved:
            raise _unapproved()
        made = dispatcher.make_batch(db, ids, admin, reason.strip() or "made by an admin")
        return {
            "outcome": "batched",
            "restaurant": made.restaurant,
            "orders": made.orders,
            "route_minutes": round(made.route_minutes, 1),
            "message": "Batched. Dispatch is offering the trip to a free rider.",
        }

    return await run_tool(wrapper, "create_batch", "Asked to batch orders", ADMIN, work, {"orders": len(orders)})


@function_tool(needs_approval=_needs_ok(DISPATCH))
async def dispatch_now(wrapper: RunContextWrapper[AIContext], reason: Annotated[str, Field(max_length=200)]) -> str:
    """Run a dispatch pass now without waiting for batch partners: every READY order
    goes out in the groups the planner makes, and offers go to free riders. Use it only
    when the admin asks. The admin confirms in the app first.

    Args:
        reason: Why, briefly.
    """
    ctx = wrapper.context

    def work(db, admin: User):
        if not ctx.take_approval(DISPATCH, DISPATCH_ENTITY):
            raise _unapproved()
        report = dispatcher.run(db, no_wait=True)
        if not report.ran:
            raise Conflict("Another dispatch pass was running at that moment; try again in a few seconds.")
        return {
            "outcome": "dispatched",
            "batches_created": report.batches_created,
            "offers_made": report.offers_made,
            "offers_expired": report.offers_expired,
            "message": f"Done: {report.batches_created} new trip{'' if report.batches_created == 1 else 's'}, "
            f"{report.offers_made} offer{'' if report.offers_made == 1 else 's'} sent to riders.",
        }

    return await run_tool(wrapper, "dispatch_now", "Asked to dispatch now", ADMIN, work)


BATCHING_TOOLS = [batching_preview, check_batch, kitchen_slots, create_batch, dispatch_now]
CONFIRMABLE = {"create_batch": describe, "dispatch_now": describe}
