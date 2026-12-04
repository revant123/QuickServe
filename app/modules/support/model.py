"""Support tickets: a customer's problem that needs a person.

The AI assistant opens one when it can't resolve something itself (a refund
for a delivered order, a missing item, food quality). Customers will also be
able to open them from the app. One open ticket per order and topic: asking
twice returns the same ticket instead of filling the queue with duplicates.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, Timestamps, UUIDPrimaryKey


class TicketCategory(str, enum.Enum):
    ORDER_DELAY = "ORDER_DELAY"
    MISSING_OR_WRONG_ITEM = "MISSING_OR_WRONG_ITEM"
    FOOD_QUALITY = "FOOD_QUALITY"
    REFUND = "REFUND"
    CANCELLATION = "CANCELLATION"
    PAYMENT = "PAYMENT"
    RIDER = "RIDER"
    OTHER = "OTHER"


class TicketStatus(str, enum.Enum):
    OPEN = "OPEN"  # nobody has picked it up yet
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"  # dealt with; the note says how
    CLOSED = "CLOSED"  # closed without action (duplicate, no reply)


OPEN_STATUSES = (TicketStatus.OPEN, TicketStatus.IN_PROGRESS)


class SupportTicket(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "support_tickets"

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    category: Mapped[TicketCategory] = mapped_column(Enum(TicketCategory, name="ticket_category"))
    status: Mapped[TicketStatus] = mapped_column(
        Enum(TicketStatus, name="ticket_status"), default=TicketStatus.OPEN, server_default=text("'OPEN'")
    )
    description: Mapped[str] = mapped_column(String(1000))
    source: Mapped[str] = mapped_column(String(20))  # ai_assistant, app
    resolution_note: Mapped[str | None] = mapped_column(String(500))
    handled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        Index("ix_support_tickets_status_created", "status", "created_at"),
        Index("ix_support_tickets_customer", "customer_id", text("created_at DESC")),
        # One open ticket per customer, order and topic: duplicates return the existing one.
        Index(
            "uq_support_tickets_one_open",
            "customer_id",
            text("coalesce(order_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            "category",
            unique=True,
            postgresql_where=text("status IN ('OPEN', 'IN_PROGRESS')"),
        ),
    )


class SupportTicketEvent(UUIDPrimaryKey, Base):
    """Append-only history of a ticket."""

    __tablename__ = "support_ticket_events"

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support_tickets.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[TicketStatus | None] = mapped_column(
        Enum(TicketStatus, name="ticket_status", create_type=False)
    )
    to_status: Mapped[TicketStatus] = mapped_column(Enum(TicketStatus, name="ticket_status", create_type=False))
    note: Mapped[str | None] = mapped_column(String(500))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
