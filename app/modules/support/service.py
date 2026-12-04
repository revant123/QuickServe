"""Support tickets: open (customers, the AI assistant on their behalf), list, update (admins)."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import Forbidden, InvalidTransition, NotFound
from app.database.session import transaction
from app.modules.orders import service as orders
from app.modules.orders.model import Order
from app.modules.restaurants.model import Restaurant
from app.modules.support.model import OPEN_STATUSES, SupportTicket, SupportTicketEvent, TicketCategory, TicketStatus
from app.modules.support.schema import AdminTicketOut, TicketOut
from app.modules.users.model import Role, User

# Which moves an admin may make. Resolved and closed tickets can be reopened:
# a customer who writes back about the same problem shouldn't start from zero.
MOVES = {
    TicketStatus.OPEN: {TicketStatus.IN_PROGRESS, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.IN_PROGRESS: {TicketStatus.OPEN, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.RESOLVED: {TicketStatus.OPEN},
    TicketStatus.CLOSED: {TicketStatus.OPEN},
}


def open_ticket(
    db: Session,
    customer: User,
    category: TicketCategory,
    description: str,
    order_id: uuid.UUID | None = None,
    source: str = "app",
) -> tuple[SupportTicket, bool]:
    """(ticket, created). An open ticket for the same order and topic is returned
    instead of a new one, so asking twice (or a repeated tool call) can't duplicate it."""
    if customer.role is not Role.CUSTOMER:
        raise Forbidden("Only customers open support tickets")
    with transaction(db):
        if order_id is not None:
            orders.get_order(db, order_id, customer)  # 404 unless it's theirs
        existing = db.execute(
            select(SupportTicket)
            .where(
                SupportTicket.customer_id == customer.id,
                SupportTicket.order_id.is_(None) if order_id is None else SupportTicket.order_id == order_id,
                SupportTicket.category == category,
                SupportTicket.status.in_(OPEN_STATUSES),
            )
            .with_for_update()
        ).scalar_one_or_none()
        if existing:
            return existing, False
        ticket = SupportTicket(
            customer_id=customer.id,
            order_id=order_id,
            category=category,
            description=description.strip(),
            source=source,
        )
        db.add(ticket)
        db.flush()
        db.add(
            SupportTicketEvent(ticket_id=ticket.id, from_status=None, to_status=TicketStatus.OPEN, actor_id=customer.id)
        )
    return ticket, True


def my_tickets(db: Session, customer: User, limit: int = 20) -> list[SupportTicket]:
    return list(
        db.execute(
            select(SupportTicket)
            .where(SupportTicket.customer_id == customer.id)
            .order_by(SupportTicket.created_at.desc())
            .limit(limit)
        ).scalars()
    )


def admin_list(db: Session, status: TicketStatus | None, limit: int = 50) -> list[AdminTicketOut]:
    stmt = (
        select(SupportTicket, User.name, Restaurant.name)
        .join(User, User.id == SupportTicket.customer_id)
        .outerjoin(Order, Order.id == SupportTicket.order_id)
        .outerjoin(Restaurant, Restaurant.id == Order.restaurant_id)
        .order_by(SupportTicket.created_at.desc())
        .limit(limit)
    )
    if status is not None:
        stmt = stmt.where(SupportTicket.status == status)
    return [
        AdminTicketOut(
            **TicketOut.model_validate(t).model_dump(),
            customer_id=t.customer_id,
            customer_name=who,
            restaurant_name=place,
        )
        for t, who, place in db.execute(stmt).all()
    ]


def update(db: Session, ticket_id: uuid.UUID, to: TicketStatus, note: str | None, admin: User) -> SupportTicket:
    with transaction(db):
        ticket = db.execute(
            select(SupportTicket).where(SupportTicket.id == ticket_id).with_for_update()
        ).scalar_one_or_none()
        if ticket is None:
            raise NotFound("Ticket not found")
        if to not in MOVES[ticket.status]:
            raise InvalidTransition(f"A {ticket.status.value} ticket can't move to {to.value}")
        db.add(
            SupportTicketEvent(
                ticket_id=ticket.id, from_status=ticket.status, to_status=to, note=note, actor_id=admin.id
            )
        )
        ticket.status = to
        ticket.handled_by = admin.id
        if to in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            ticket.resolution_note = note
    return ticket
