"""Store Manager tools (store owners for their own stores; admins for any).

Every tool finds the store through store_actions.store, which applies the same
rule as the rest of the API (ensure_can_manage): an owner's own, assigned
stores, with an ACTIVE account. Another store looks exactly like a missing one,
so a tool can't even confirm it exists.

Numbers come from code (stores.insights, stores.performance), already rounded,
and without timestamps, so the output guardrails can check every minute and
percentage the model repeats.

Three tools change something; each pauses for a yes (store_actions.py says
whose), and acts only if the server's approval record matches.
"""

import asyncio
import uuid
from datetime import timedelta
from typing import Annotated, Literal

from agents import RunContextWrapper, function_tool
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import Conflict, NotFound
from app.database.session import SessionLocal
from app.modules.ai import store_actions
from app.modules.ai.context import AIContext, Confirmation
from app.modules.ai.requests import KITCHEN_CAPACITY
from app.modules.ai.tools.runner import ToolArgumentError, run_tool
from app.modules.menu.model import MenuItem
from app.modules.menu.repository import db_now
from app.modules.orders.kitchen import ACTIVE
from app.modules.orders.model import Order
from app.modules.restaurants import service as restaurants
from app.modules.restaurants.model import Restaurant
from app.modules.stores import insights, performance
from app.modules.stores.model import StoreManagerAssignment
from app.modules.users.model import Role, User

STORE_ROLES = {Role.STORE_OWNER, Role.ADMIN}
Days = Literal[7, 14, 30]


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def resolve_store(db: Session, user: User, ctx: AIContext, ref: str | None) -> Restaurant:
    """The store meant: an id, a name (or part of one), the store selected in the
    app, or an owner's only store. Always through the access check."""
    ref = (ref or "").strip()
    if ref:
        try:
            return store_actions.store(db, user, uuid.UUID(ref))
        except ValueError:
            pass
        q = select(Restaurant).where(Restaurant.name.ilike(_like(ref), escape="\\")).order_by(Restaurant.name).limit(6)
        if user.role is Role.STORE_OWNER:
            q = q.join(StoreManagerAssignment, StoreManagerAssignment.store_id == Restaurant.id).where(
                StoreManagerAssignment.manager_id == user.id
            )
        found = list(db.execute(q).scalars())
        exact = [r for r in found if r.name.lower() == ref.lower()]
        if len(exact) == 1 or len(found) == 1:
            return store_actions.store(db, user, (exact or found)[0].id)
        if not found:
            raise NotFound("Store not found")
        raise ToolArgumentError("Which store? It could be: " + ", ".join(r.name for r in found))
    if ctx.store_hint:
        return store_actions.store(db, user, ctx.store_hint)
    if user.role is Role.STORE_OWNER:
        mine = restaurants.list_mine(db, user)
        if len(mine) == 1:
            return mine[0]
        if mine:
            raise ToolArgumentError("Which store? You manage: " + ", ".join(r.name for r in mine))
        raise NotFound("Store not found")
    raise ToolArgumentError("Which store? Give its name.")


def _period(db: Session, days: int):
    return insights.period(db_now(db), days)


# ---------- reading ----------


@function_tool
async def my_stores(
    wrapper: RunContextWrapper[AIContext], query: Annotated[str | None, Field(max_length=100)] = None
) -> str:
    """The stores you can manage, with whether each is taking orders. Admins: stores
    whose name matches `query`.

    Args:
        query: Part of a store's name (required for admins).
    """
    ctx = wrapper.context

    def work(db, user: User):
        if user.role is Role.ADMIN:
            if not query or len(query.strip()) < 2:
                raise ToolArgumentError("Give at least two letters of the store's name.")
            stores = list(
                db.execute(
                    select(Restaurant)
                    .where(Restaurant.name.ilike(_like(query.strip()), escape="\\"))
                    .order_by(Restaurant.name)
                    .limit(8)
                ).scalars()
            )
        else:
            stores = [r for r in restaurants.list_mine(db, user) if not query or query.lower() in r.name.lower()]
        return {
            "stores": [{"store_id": str(r.id), "name": r.name, "taking_orders": r.is_open} for r in stores],
            "selected_in_app": str(ctx.store_hint) if ctx.store_hint else None,
        }

    return await run_tool(wrapper, "my_stores", "Looked up stores", STORE_ROLES, work)


@function_tool
async def store_performance(wrapper: RunContextWrapper[AIContext], store: str | None = None, days: Days = 7) -> str:
    """Orders, completion, food sales, average order value, preparation time and rating
    for one store over the last 7, 14 or 30 days.

    Args:
        store: The store's name or id (leave out for the store selected in the app).
        days: How many days back.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        p = performance.for_store(db, place.id, user, days).stores[0]
        return {
            "store": place.name,
            "days": days,
            "taking_orders": place.is_open,
            "orders": p.orders,
            "delivered": p.delivered,
            "cancelled_or_rejected": p.cancelled_or_rejected,
            "missed_not_accepted_in_time": p.missed,
            "food_sales_rupees": str(p.food_sales),
            "average_order_value_rupees": str(p.avg_order_value) if p.avg_order_value is not None else None,
            "average_prep_minutes": p.avg_prep_minutes,
            "completion_percent": round(p.completion_rate * 100, 1) if p.completion_rate is not None else None,
            "rating": str(p.rating) if p.rating is not None else None,
            "rating_count": p.rating_count,
        }

    return await run_tool(
        wrapper, "store_performance", "Checked the store's numbers", STORE_ROLES, work, {"days": days}
    )


@function_tool
async def orders_now(wrapper: RunContextWrapper[AIContext], store: str | None = None) -> str:
    """The store's live orders right now, by stage, with how long the oldest in each
    stage has been there, and how long is left to accept the most urgent new order.

    Args:
        store: The store's name or id (leave out for the store selected in the app).
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        now = db_now(db)
        rows = db.execute(
            select(Order.status, func.count(), func.min(Order.created_at), func.min(Order.accept_by))
            .where(Order.restaurant_id == place.id, Order.status.in_(ACTIVE))
            .group_by(Order.status)
        ).all()
        stages = {}
        for status, n, oldest, accept_by in rows:
            stages[status.value] = {"orders": n, "oldest_placed_minutes_ago": insights_minutes(now - oldest)}
            if status.value == "PAID" and accept_by is not None:
                stages[status.value]["minutes_left_to_accept_most_urgent"] = insights_minutes(accept_by - now)
        return {"store": place.name, "taking_orders": place.is_open, "stages": stages}

    return await run_tool(wrapper, "orders_now", "Checked live orders", STORE_ROLES, work)


def insights_minutes(delta: timedelta) -> int:
    return round(delta.total_seconds() / 60)


@function_tool
async def prep_times(wrapper: RunContextWrapper[AIContext], store: str | None = None, days: Days = 7) -> str:
    """How long the kitchen takes from accepting an order to marking it ready: median,
    90th percentile, how often it's over the promised time, by hour of day, and the
    dishes in the slowest orders.

    Args:
        store: The store's name or id (leave out for the store selected in the app).
        days: How many days back.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        since, until = _period(db, days)
        return {"store": place.name, "days": days, **insights.prep(db, place, since, until).model_dump(mode="json")}

    return await run_tool(wrapper, "prep_times", "Checked preparation times", STORE_ROLES, work, {"days": days})


@function_tool
async def sold_out_items(wrapper: RunContextWrapper[AIContext], store: str | None = None, days: Days = 7) -> str:
    """Dishes that ran out of stock: how often, how soon after each restock, and whether
    they're out right now.

    Args:
        store: The store's name or id (leave out for the store selected in the app).
        days: How many days back.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        since, until = _period(db, days)
        report = insights.sold_out(db, place, since, until)
        return {
            "store": place.name,
            "days": days,
            "sold_out_now": report.sold_out_now,
            "items": [
                {
                    "menu_item_id": str(i.menu_item_id),
                    "name": i.name,
                    "times_sold_out": i.times_sold_out,
                    "restocks": i.restocks,
                    "median_minutes_to_sell_out": i.median_minutes_to_sell_out,
                    "sold_out_now": i.sold_out_now,
                    "last_sold_out_days_ago": (until - i.last_sold_out_at).days,
                }
                for i in report.items
            ],
        }

    return await run_tool(wrapper, "sold_out_items", "Checked what sold out", STORE_ROLES, work, {"days": days})


@function_tool
async def menu_items(
    wrapper: RunContextWrapper[AIContext],
    store: str | None = None,
    query: Annotated[str | None, Field(max_length=100)] = None,
) -> str:
    """The store's menu items (up to 15), optionally matching a name: whether each can be
    ordered, its stock, and its id (needed to switch it on or off).

    Args:
        store: The store's name or id (leave out for the store selected in the app).
        query: Part of a dish's name.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        q = select(MenuItem).where(MenuItem.restaurant_id == place.id).order_by(MenuItem.name).limit(15)
        if query:
            q = q.where(MenuItem.name.ilike(_like(query.strip()), escape="\\"))
        now = db_now(db)
        return {
            "store": place.name,
            "items": [
                {
                    "menu_item_id": str(i.id),
                    "name": i.name,
                    "switched_on": i.is_available and (i.unavailable_until is None or i.unavailable_until <= now),
                    "stock_left": None if not i.track_stock or i.stock is None else max(i.stock - i.consumed, 0),
                    "sold_out": i.sold_out_at is not None,
                }
                for i in db.execute(q).scalars()
            ],
        }

    return await run_tool(wrapper, "menu_items", "Looked at the menu", STORE_ROLES, work)


# ---------- changes: each pauses for a yes ----------


def _possible(check):
    """needs_approval: pause only when the change is possible and allowed."""

    async def needs(wrapper: RunContextWrapper[AIContext], params: dict, call_id: str) -> bool:
        ctx = wrapper.context
        if ctx.role not in STORE_ROLES:
            return False

        def run() -> bool:
            with SessionLocal() as db:
                user = db.get(User, ctx.user_id)
                try:
                    return check(db, user, ctx, params) is None
                except Exception:
                    return False  # the tool will explain (not found, bad id); nothing to confirm

        return await asyncio.to_thread(run)

    return needs


def _open_check(db, user, ctx, params):
    return store_actions.why_not_open(resolve_store(db, user, ctx, params.get("store")), bool(params.get("open")))


def _item_check(db, user, ctx, params):
    found, _ = store_actions.item(db, user, uuid.UUID(str(params.get("menu_item_id"))))
    return store_actions.why_not_item(found, bool(params.get("available")))


def _capacity_check(db, user, ctx, params):
    return store_actions.why_not_capacity(
        db, resolve_store(db, user, ctx, params.get("store")), int(params.get("orders_per_slot"))
    )


def describe(db, user: User, tool: str, args: dict) -> Confirmation:
    ctx = AIContext(user_id=user.id, role=user.role, conversation_id=None, run_id=None)
    if tool == "set_store_open":
        place, open_ = resolve_store(db, user, ctx, args.get("store")), bool(args.get("open"))
        return Confirmation(
            action=store_actions.RESUME if open_ else store_actions.PAUSE,
            entity_type="restaurant",
            entity_id=place.id,
            summary=store_actions.describe_open(place, open_),
            arguments={"store_id": str(place.id)},
        )
    if tool == "set_item_availability":
        found, place = store_actions.item(db, user, uuid.UUID(str(args["menu_item_id"])))
        available = bool(args.get("available"))
        return Confirmation(
            action=store_actions.ITEM_ON if available else store_actions.ITEM_OFF,
            entity_type="menu_item",
            entity_id=found.id,
            summary=store_actions.describe_item(found, place, available),
            arguments={"menu_item_id": str(found.id), "store_id": str(place.id)},
        )
    place, n = resolve_store(db, user, ctx, args.get("store")), int(args["orders_per_slot"])
    return Confirmation(
        action=KITCHEN_CAPACITY,
        entity_type="restaurant",
        entity_id=place.id,
        summary=store_actions.describe_capacity(db, user, place, n, str(args.get("reason", "")).strip()),
        arguments={"store_id": str(place.id), "per_slot": n},
    )


def _unapproved() -> Conflict:
    # Only reachable if the SDK ran the tool without the pause it asked for.
    return Conflict("This needs a yes in the app first. Ask again.")


@function_tool(needs_approval=_possible(_open_check))
async def set_store_open(
    wrapper: RunContextWrapper[AIContext], store: Annotated[str, Field(max_length=150)], open: bool
) -> str:
    """Pause new orders at a store (open=false) or start taking them again (open=true),
    like the partner app's switch. Orders already placed carry on. The person confirms
    in the app first; you don't need to ask "are you sure?".

    Args:
        store: The store's name or id.
        open: true to take orders, false to pause them.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        action = store_actions.RESUME if open else store_actions.PAUSE
        approved = ctx.take_approval(action, place.id)
        why = store_actions.why_not_open(place, open)
        if why:
            raise Conflict(why)
        if not approved:
            raise _unapproved()
        return store_actions.set_open(db, user, place, open)

    label = "Asked to take orders again" if open else "Asked to pause new orders"
    return await run_tool(wrapper, "set_store_open", label, STORE_ROLES, work, {"open": open})


@function_tool(needs_approval=_possible(_item_check))
async def set_item_availability(wrapper: RunContextWrapper[AIContext], menu_item_id: str, available: bool) -> str:
    """Switch a dish off (available=false) so it can't be ordered, or back on
    (available=true), like the menu's switch. The person confirms in the app first.

    Args:
        menu_item_id: The dish's id, from menu_items or sold_out_items.
        available: true to switch it on, false to switch it off.
    """
    ctx = wrapper.context

    def work(db, user: User):
        try:
            item_id = uuid.UUID(menu_item_id.strip())
        except ValueError:
            raise ToolArgumentError("That isn't a menu item id. Look it up with menu_items first.") from None
        found, _ = store_actions.item(db, user, item_id)
        action = store_actions.ITEM_ON if available else store_actions.ITEM_OFF
        approved = ctx.take_approval(action, found.id)
        why = store_actions.why_not_item(found, available)
        if why:
            raise Conflict(why)
        if not approved:
            raise _unapproved()
        return store_actions.set_item(db, user, found, available)

    label = "Asked to switch a dish on" if available else "Asked to switch a dish off"
    return await run_tool(
        wrapper, "set_item_availability", label, STORE_ROLES, work, {"menu_item_id": menu_item_id[:40]}
    )


@function_tool(needs_approval=_possible(_capacity_check))
async def request_kitchen_capacity(
    wrapper: RunContextWrapper[AIContext],
    store: Annotated[str, Field(max_length=150)],
    orders_per_slot: Annotated[int, Field(ge=1, le=500)],
    reason: Annotated[str, Field(max_length=300)],
) -> str:
    """Change how many orders the store's kitchen accepts per delivery slot. For a store
    owner this sends a request to a QuickServe admin, who decides; for an admin it
    changes it. The person confirms in the app first.

    Args:
        store: The store's name or id.
        orders_per_slot: The new limit.
        reason: Why, briefly (an admin reads it).
    """
    ctx = wrapper.context

    def work(db, user: User):
        if len(reason.strip()) < 5:
            raise ToolArgumentError("Ask for a short reason first; an admin reads it.")
        place = resolve_store(db, user, ctx, store)
        approved = ctx.take_approval(KITCHEN_CAPACITY, place.id)
        why = store_actions.why_not_capacity(db, place, orders_per_slot)
        if why:
            raise Conflict(why)
        if not approved:
            raise _unapproved()
        return store_actions.capacity_change(
            db, user, place, orders_per_slot, reason.strip(), ctx.conversation_id, "store_manager"
        )

    return await run_tool(
        wrapper,
        "request_kitchen_capacity",
        "Asked to change the kitchen limit",
        STORE_ROLES,
        work,
        {"orders_per_slot": orders_per_slot},
    )


STORE_TOOLS = [
    my_stores,
    store_performance,
    orders_now,
    prep_times,
    sold_out_items,
    menu_items,
    set_store_open,
    set_item_availability,
    request_kitchen_capacity,
]
CONFIRMABLE = {"set_store_open": describe, "set_item_availability": describe, "request_kitchen_capacity": describe}
