"""Tools for the Order Support agent. Read-only in this phase.

Each body calls the orders service, which already decides who may see an
order: the customer who placed it, its store's managers, its rider, admins.
Anyone else gets "not found", so these tools can't leak someone else's order
even if the model is tricked into asking for it.
"""

from typing import Annotated

from agents import RunContextWrapper, function_tool
from pydantic import Field

from app.core.config import get_settings
from app.modules.ai.context import AIContext
from app.modules.ai.diagnosis import OrderSnapshot, diagnose
from app.modules.ai.tools.runner import parse_uuid, run_tool
from app.modules.delivery import progress
from app.modules.delivery.config import business_tz, get_config
from app.modules.menu.repository import db_now
from app.modules.orders import repository as orders_repo
from app.modules.orders import service as orders
from app.modules.orders.model import OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

CUSTOMER_OR_SUPPORT = {Role.CUSTOMER, Role.ADMIN}


def _local(t, tz) -> str | None:
    return t.astimezone(tz).strftime("%d %b, %I:%M %p") if t else None


@function_tool
async def list_my_recent_orders(
    wrapper: RunContextWrapper[AIContext], limit: Annotated[int, Field(ge=1, le=10)] = 5
) -> str:
    """List the customer's own most recent orders, newest first, with status and total.

    Use it to find which order the customer means ("my order", "the biryani one")
    before looking at one order in detail.

    Args:
        limit: How many orders to return (1-10).
    """

    def work(db, user: User):
        tz = business_tz(get_settings())
        return [
            {
                "order_id": str(o.id),
                "restaurant": o.restaurant_name,
                "status": o.status.value,
                "total_rupees": str(o.grand_total),
                "items": o.item_count,
                "dishes": [f"{i.quantity} x {i.name}" for i in o.items],
                "placed_at": _local(o.created_at, tz),
            }
            for o in orders.list_my_orders(db, user, limit, 0)
        ]

    return await run_tool(wrapper, "list_my_recent_orders", "Looked up your recent orders", {Role.CUSTOMER}, work)


@function_tool
async def get_order_details(wrapper: RunContextWrapper[AIContext], order_id: str) -> str:
    """Get one order: restaurant, items, bill total, status and the promised delivery window.

    Args:
        order_id: The order's id, as returned by list_my_recent_orders.
    """

    def work(db, user: User):
        o = orders.get_order(db, parse_uuid(order_id, "order id"), user)
        tz = business_tz(get_settings())
        restaurant = db.get(Restaurant, o.restaurant_id)
        return {
            "order_id": str(o.id),
            "restaurant": restaurant.name,
            "status": o.status.value,
            "items": [{"name": i.item_name, "quantity": i.quantity} for i in o.items],
            "total_rupees": str(o.grand_total),
            "discount_rupees": str(o.discount),
            "placed_at": _local(o.created_at, tz),
            "promised_window": (
                f"{_local(o.slot_start, tz)} to {_local(o.slot_end, tz)}" if o.slot_start and o.slot_end else None
            ),
            "rider_assigned": o.rider_id is not None,
            "cancel_reason": o.cancel_reason,
        }

    return await run_tool(
        wrapper, "get_order_details", "Checked the order", CUSTOMER_OR_SUPPORT, work, {"order_id": order_id[:40]}
    )


@function_tool
async def diagnose_order(wrapper: RunContextWrapper[AIContext], order_id: str) -> str:
    """Explain where an order is and why it might be late: payment, restaurant
    acceptance, kitchen progress, rider assignment, the trip, and the promised time.

    All times and minute counts are computed for you; use them exactly as given.
    `options` lists what the customer can do under the business rules.

    Args:
        order_id: The order's id, as returned by list_my_recent_orders.
    """
    for_admin = wrapper.context.role is Role.ADMIN

    def work(db, user: User):
        settings = get_settings()
        o = orders.get_order(db, parse_uuid(order_id, "order id"), user)  # also the permission check
        restaurant = db.get(Restaurant, o.restaurant_id)
        entered: dict[OrderStatus, object] = {}
        for e in orders_repo.list_events(db, o.id):
            entered.setdefault(e.to_status, e.created_at)
        return diagnose(
            OrderSnapshot(
                status=o.status,
                restaurant_name=restaurant.name,
                avg_prep_minutes=restaurant.avg_prep_minutes,
                created_at=o.created_at,
                pay_by=o.pay_by,
                accept_by=o.accept_by,
                slot_start=o.slot_start,
                slot_end=o.slot_end,
                cancel_reason=o.cancel_reason,
                paid=o.paid_at is not None,
                entered=entered,
                delivery=progress.for_order(db, o),
                now=db_now(db),
                tz=business_tz(settings),
                for_admin=for_admin,
                rider_stale_minutes=get_config(db).rider_stale_minutes,
            )
        )

    return await run_tool(
        wrapper,
        "diagnose_order",
        "Checked kitchen and delivery progress",
        CUSTOMER_OR_SUPPORT,
        work,
        {"order_id": order_id[:40]},
    )


ORDER_SUPPORT_TOOLS = [list_my_recent_orders, get_order_details, diagnose_order]
