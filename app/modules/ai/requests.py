"""Cancellation and refund requests: what the rules allow, and the admin decision.

Deterministic, no LLM and no SDK import (the worker uses expire()). The
assistant decides only to *ask*; this module decides what asking does:

    status                       cancel            refund
    PLACED (unpaid)              cancel now        nothing was paid
    PAID (not accepted yet)      cancel now        cancel now (full refund)
    ACCEPTED / PREPARING         ask support       ask support (cancel + full refund)
    READY / OUT_FOR_DELIVERY     not possible      support ticket
    DELIVERED                    already ended     support ticket
    CANCELLED / REJECTED         already ended     already refunded, if paid

"Cancel now" is what the customer could do in the app themselves (the orders
state machine allows it before acceptance). After acceptance only support
may cancel, and nobody can once the food is READY (the state machine allows
only pickup from there), so the request waits for an admin, who runs the same service
function as support. QuickServe has no partial refunds: a refund before
pickup is a cancellation, which refunds in full; anything later is a person's
call, through a ticket.
"""

import enum
import logging
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import Conflict, DomainError, Forbidden, NotFound
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.ai.model import AIApproval
from app.modules.delivery import admin as delivery_admin
from app.modules.menu.repository import db_now
from app.modules.orders import service as orders
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.outbox import service as outbox
from app.modules.restaurants.model import Restaurant
from app.modules.support import service as support
from app.modules.support.model import TicketCategory
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.ai")

CONFIRMATION_MINUTES = 15
ADMIN_APPROVAL_HOURS = 24
KITCHEN_CAPACITY = "kitchen_capacity"  # a store owner's request (store_actions.py)


class Plan(str, enum.Enum):
    CANCEL_NOW = "cancel_now"
    ASK_SUPPORT = "ask_support"
    TICKET = "ticket"
    NOT_POSSIBLE = "not_possible"
    ALREADY_ENDED = "already_ended"
    NOTHING_PAID = "nothing_paid"


KITCHEN = {S.ACCEPTED, S.PREPARING}  # support may still cancel these
ENDED = {S.CANCELLED, S.REJECTED, S.PAYMENT_FAILED}


def plan_for(action: str, status: S) -> Plan:
    if action == "cancel":
        if status in (S.PLACED, S.PAID):
            return Plan.CANCEL_NOW
        if status in KITCHEN:
            return Plan.ASK_SUPPORT
        if status in (S.READY, S.OUT_FOR_DELIVERY):
            return Plan.NOT_POSSIBLE
        return Plan.ALREADY_ENDED
    # refund
    if status is S.PLACED:
        return Plan.NOTHING_PAID
    if status is S.PAID:
        return Plan.CANCEL_NOW
    if status in KITCHEN:
        return Plan.ASK_SUPPORT
    if status in (S.READY, S.OUT_FOR_DELIVERY, S.DELIVERED):
        return Plan.TICKET
    return Plan.ALREADY_ENDED


NEEDS_CONFIRMATION = {Plan.CANCEL_NOW, Plan.ASK_SUPPORT}


def plan_for_order(db: Session, action: str, order_id: uuid.UUID, customer: User) -> tuple[Plan, Order]:
    order = orders.get_order(db, order_id, customer)  # 404 unless it's theirs
    return plan_for(action, order.status), order


def describe(db: Session, action: str, order: Order) -> str:
    """The sentence the customer confirms, from real data (never model text)."""
    place = db.get(Restaurant, order.restaurant_id).name
    plan = plan_for(action, order.status)
    amount = f"₹{order.grand_total}"
    if plan is Plan.CANCEL_NOW:
        paid = order.paid_at is not None
        return f"Cancel your {amount} order from {place}" + (" and refund it in full" if paid else "") + "?"
    if plan is Plan.ASK_SUPPORT:
        return (
            f"Ask our support team to cancel your {amount} order from {place} and refund it in full? "
            "The restaurant has already started on it, so support decides."
        )
    return f"{action.title()} your order from {place}?"


def carry_out(
    db: Session,
    action: str,
    order_id: uuid.UUID,
    customer: User,
    reason: str,
    conversation_id: uuid.UUID | None,
    agent: str,
) -> dict:
    """Run a cancellation or refund request after the customer confirmed it
    (or, for tickets, straight away). Re-checks everything: the order may have
    moved on while the customer was deciding."""
    plan, order = plan_for_order(db, action, order_id, customer)
    place = db.get(Restaurant, order.restaurant_id).name
    if plan is Plan.CANCEL_NOW:
        paid = order.paid_at is not None
        orders.cancel(db, order.id, customer, (reason or "Cancelled by the customer")[:300])
        return {
            "outcome": "cancelled",
            "refunded": paid,
            "message": "Cancelled." + (" A full refund was issued." if paid else ""),
        }
    if plan is Plan.ASK_SUPPORT:
        approval, created = request_admin_approval(db, action, order, place, customer, reason, conversation_id, agent)
        return {
            "outcome": "sent_to_support",
            "request_id": str(approval.id),
            "already_requested": not created,
            "message": "Sent to our support team. You'll get a notification when they decide (usually within a few hours).",
        }
    if plan is Plan.TICKET:
        ticket, created = support.open_ticket(
            db,
            customer,
            TicketCategory.REFUND,
            reason or "Refund requested through the assistant",
            order.id,
            "ai_assistant",
        )
        return {
            "outcome": "ticket",
            "ticket_id": str(ticket.id),
            "already_open": not created,
            "message": "A support agent will review it and reply. Refunds after pickup are decided by a person.",
        }
    if plan is Plan.NOTHING_PAID:
        return {
            "outcome": "nothing_paid",
            "message": "No payment was taken for this order, so there's nothing to refund.",
        }
    if plan is Plan.NOT_POSSIBLE:
        return {
            "outcome": "not_possible",
            "message": "The food is ready or already on the way, so it can't be cancelled now. "
            "If something goes wrong with the delivery, a support ticket can be opened.",
        }
    refunded = order.paid_at is not None and order.status in ENDED and order.status is not S.PAYMENT_FAILED
    return {
        "outcome": "already_ended",
        "status": order.status.value,
        "message": f"This order is already {order.status.value.lower().replace('_', ' ')}."
        + (" The payment was refunded." if refunded else ""),
    }


def request_admin_approval(
    db: Session,
    action: str,
    order: Order,
    place: str,
    customer: User,
    reason: str,
    conversation_id: uuid.UUID | None,
    agent: str,
) -> tuple[AIApproval, bool]:
    """(request, created). A pending request for the same order and action is
    returned instead of a second one."""
    kind = "cancel_order" if action == "cancel" else "refund_order"
    with transaction(db):
        existing = db.execute(
            select(AIApproval)
            .where(
                AIApproval.kind == "admin",
                AIApproval.status == "PENDING",
                AIApproval.action == kind,
                AIApproval.entity_id == order.id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if existing:
            return existing, False
        approval = AIApproval(
            kind="admin",
            action=kind,
            summary=f"{'Cancel' if action == 'cancel' else 'Cancel and refund'} order from {place} (₹{order.grand_total}, "
            f"status {order.status.value}) at the customer's request",
            requested_by=customer.id,
            requesting_agent=agent,
            conversation_id=conversation_id,
            entity_type="order",
            entity_id=order.id,
            arguments={"order_id": str(order.id)},
            reason=(reason or "")[:300] or None,
            expires_at=db_now(db) + timedelta(hours=ADMIN_APPROVAL_HOURS),
        )
        db.add(approval)
    log_event(log, logging.INFO, "ai approval requested", action=kind, order_id=order.id, agent=agent)
    return approval, True


def admin_requests(db: Session, status: str | None, limit: int = 50) -> list[tuple[AIApproval, str]]:
    stmt = (
        select(AIApproval, User.name)
        .join(User, User.id == AIApproval.requested_by)
        .where(AIApproval.kind == "admin")
        .order_by(AIApproval.created_at.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(AIApproval.status == status)
    return list(db.execute(stmt).all())


def decide(db: Session, approval_id: uuid.UUID, admin: User, approve: bool, note: str | None) -> AIApproval:
    """An admin approves or rejects. Approving runs the action through the same
    service an admin would use by hand: the orders service as support for a
    cancellation, the delivery settings for a store's kitchen limit.

    Step 1 (one transaction): lock the row; only a PENDING, unexpired row can be
    decided. Step 2: run the action. Step 3: record EXECUTED or FAILED and tell
    the customer. If the process died between 2 and 3, the row stays APPROVED,
    never PENDING, so nobody can execute it a second time.
    """
    if admin.role is not Role.ADMIN:
        raise Forbidden("Only admins decide these requests")
    with transaction(db):
        approval = db.execute(
            select(AIApproval).where(AIApproval.id == approval_id, AIApproval.kind == "admin").with_for_update()
        ).scalar_one_or_none()
        if approval is None:
            raise NotFound("Request not found")
        if approval.status != "PENDING":
            raise Conflict(f"This request was already {approval.status.lower()}")
        if approval.requested_by == admin.id:
            raise Forbidden("You can't decide a request you made")
        now = db_now(db)
        if approval.expires_at <= now:
            raise Conflict("This request has expired")
        approval.status = "APPROVED" if approve else "REJECTED"
        approval.decided_by, approval.decided_at, approval.decision_note = admin.id, now, note

    if approve:
        try:
            status, result = "EXECUTED", _execute(db, approval, admin)
        except DomainError as exc:  # e.g. the rider picked it up in the meantime
            db.rollback()
            status, result = "FAILED", str(exc)[:500]
    else:
        status, result = "REJECTED", None

    with transaction(db):
        approval = db.get(AIApproval, approval.id, populate_existing=True)
        approval.status = status
        approval.result = result
        if status in ("EXECUTED", "FAILED"):
            approval.executed_at = func.now()
        _notify(db, approval)
    log_event(log, logging.INFO, "ai approval decided", approval_id=approval.id, status=status, admin_id=admin.id)
    return approval


def _execute(db: Session, approval: AIApproval, admin: User) -> str:
    """Run what was approved, through the same service function an admin would
    use by hand. Returns the result to record; a DomainError means FAILED."""
    if approval.action == KITCHEN_CAPACITY:
        per_slot = approval.arguments.get("per_slot")
        delivery_admin.set_restaurant_capacity(db, approval.entity_id, per_slot)
        return f"Kitchen limit set to {per_slot} orders per slot."
    why = f"Support approved the customer's request. {approval.reason or ''}".strip()[:300]
    order = db.get(Order, approval.entity_id)
    paid, amount = order.paid_at is not None, order.grand_total
    orders.cancel(db, approval.entity_id, admin, why)
    return f"Order cancelled and ₹{amount} refunded in full." if paid else "Order cancelled (it hadn't been paid)."


def _notify(db: Session, approval: AIApproval) -> None:
    if approval.entity_type == "restaurant":
        place = db.get(Restaurant, approval.entity_id)
        outbox.record(
            db,
            "store.request_decided",
            "ai_approval",
            approval.id,
            {
                "requested_by": str(approval.requested_by),
                "restaurant_name": place.name if place else "your store",
                "what": f"changing the kitchen limit to {approval.arguments.get('per_slot')} orders per slot",
                "status": approval.status,
                "note": approval.decision_note,
            },
        )
        return
    order = db.get(Order, approval.entity_id)
    place = db.get(Restaurant, order.restaurant_id).name if order else "the restaurant"
    outbox.record(
        db,
        "support.request_decided",
        "ai_approval",
        approval.id,
        {
            "customer_id": str(approval.requested_by),
            "restaurant_name": place,
            "action": approval.action,
            "status": approval.status,
            "note": approval.decision_note,
        },
    )


def expire(db: Session) -> int:
    """Pending requests past their time: confirmations quietly, admin requests
    with a notification so whoever asked knows to try again or contact support."""
    with transaction(db):
        expired = db.execute(
            update(AIApproval)
            .where(AIApproval.status == "PENDING", AIApproval.expires_at <= func.now())
            .values(status="EXPIRED", run_state=None)
            .returning(AIApproval.id, AIApproval.kind)
        ).all()
        for approval_id, kind in expired:
            if kind == "admin":
                _notify(db, db.get(AIApproval, approval_id))
    return len(expired)
