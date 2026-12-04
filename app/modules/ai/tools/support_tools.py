"""Order Support actions: open a ticket, request a cancellation or a refund.

Cancellation and refund requests pause for the customer's confirmation when
they would actually do something (cancel now, or ask support). The SDK's
needs_approval check decides that from the order's real status, with the
same rules the action will use (requests.plan_for). A request that can only
end in "not possible" or a ticket doesn't make the customer confirm first.
"""

import asyncio
import uuid
from typing import Annotated, Literal

from agents import RunContextWrapper, function_tool
from pydantic import Field

from app.database.session import SessionLocal
from app.modules.ai import requests
from app.modules.ai.context import AIContext, Confirmation
from app.modules.ai.tools.runner import ToolArgumentError, parse_uuid, run_tool
from app.modules.support import service as support
from app.modules.support.model import TicketCategory
from app.modules.users.model import Role, User

CUSTOMER = {Role.CUSTOMER}

Category = Literal[
    "ORDER_DELAY", "MISSING_OR_WRONG_ITEM", "FOOD_QUALITY", "REFUND", "CANCELLATION", "PAYMENT", "RIDER", "OTHER"
]


def _needs_confirmation(action: str):
    async def check(wrapper: RunContextWrapper[AIContext], params: dict, call_id: str) -> bool:
        ctx = wrapper.context
        if ctx.role is not Role.CUSTOMER:
            return False  # the tool itself refuses other roles

        def plan() -> bool:
            with SessionLocal() as db:
                user = db.get(User, ctx.user_id)
                try:
                    p, _ = requests.plan_for_order(db, action, uuid.UUID(str(params.get("order_id"))), user)
                except Exception:
                    return False  # not theirs / bad id: the tool will say so, nothing to confirm
                return p in requests.NEEDS_CONFIRMATION

        return await asyncio.to_thread(plan)

    return check


def describe(db, user: User, tool: str, args: dict) -> Confirmation:
    """The sentence the customer confirms, for a paused cancellation or refund."""
    action = "cancel" if tool == "request_cancellation" else "refund"
    _, order = requests.plan_for_order(db, action, uuid.UUID(args["order_id"]), user)
    return Confirmation(
        action="cancel_order" if action == "cancel" else "refund_order",
        entity_type="order",
        entity_id=order.id,
        summary=requests.describe(db, action, order),
    )


@function_tool
async def create_support_ticket(
    wrapper: RunContextWrapper[AIContext],
    category: Category,
    description: Annotated[str, Field(min_length=5, max_length=1000)],
    order_id: str | None = None,
) -> str:
    """Open a support ticket so a person follows up: for problems you can't resolve
    (missing items, food quality, a refund after delivery, anything unresolved).
    Asking twice for the same order and category returns the ticket already open.

    Args:
        category: The topic of the problem.
        description: The customer's problem in their own words, with the relevant details.
        order_id: The order it's about, if any (from list_my_recent_orders).
    """

    def work(db, user: User):
        oid = parse_uuid(order_id, "order id") if order_id else None
        ticket, created = support.open_ticket(db, user, TicketCategory(category), description, oid, "ai_assistant")
        return {"ticket_id": str(ticket.id), "status": ticket.status.value, "already_open": not created}

    return await run_tool(
        wrapper,
        "create_support_ticket",
        "Opened a support ticket",
        CUSTOMER,
        work,
        {"order_id": (order_id or "")[:40], "category": category},
    )


def _request(action: str):
    async def body(wrapper: RunContextWrapper[AIContext], order_id: str, reason: str) -> str:
        def work(db, user: User):
            if not reason.strip():
                raise ToolArgumentError("Ask the customer for a short reason first.")
            ctx = wrapper.context
            return requests.carry_out(
                db, action, parse_uuid(order_id, "order id"), user, reason.strip(), ctx.conversation_id, "order_support"
            )

        label = "Requested a cancellation" if action == "cancel" else "Requested a refund"
        return await run_tool(
            wrapper,
            f"request_{'cancellation' if action == 'cancel' else 'refund'}",
            label,
            CUSTOMER,
            work,
            {"order_id": order_id[:40]},
        )

    return body


@function_tool(needs_approval=_needs_confirmation("cancel"))
async def request_cancellation(
    wrapper: RunContextWrapper[AIContext], order_id: str, reason: Annotated[str, Field(max_length=300)]
) -> str:
    """Cancel the customer's order, following QuickServe's rules: cancelled at once if the
    restaurant hasn't accepted it; sent to support if it's being prepared; not possible
    once the food is ready or on the way. The customer confirms in the app before
    anything happens; you don't need to ask "are you sure?" yourself.

    Args:
        order_id: The order to cancel (from list_my_recent_orders).
        reason: The customer's reason, briefly.
    """
    return await _request("cancel")(wrapper, order_id, reason)


@function_tool(needs_approval=_needs_confirmation("refund"))
async def request_refund(
    wrapper: RunContextWrapper[AIContext], order_id: str, reason: Annotated[str, Field(max_length=300)]
) -> str:
    """Ask for a refund, following QuickServe's rules: before pickup a refund means
    cancelling the order (a full refund; support decides once cooking has started);
    after pickup or delivery a support agent reviews it through a ticket. There are
    no partial refunds. The customer confirms in the app when that's needed.

    Args:
        order_id: The order (from list_my_recent_orders).
        reason: Why they want a refund, briefly.
    """
    return await _request("refund")(wrapper, order_id, reason)


SUPPORT_TOOLS = [create_support_ticket, request_cancellation, request_refund]
CONFIRMABLE = {"request_cancellation": describe, "request_refund": describe}
