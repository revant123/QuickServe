"""What the AI module stores: conversations, their messages, and a record of
every agent run and tool call.

Kept small on purpose. Conversations are deleted after
AI_CONVERSATION_RETENTION_DAYS (the worker does it) or when the person deletes
them; runs and tool calls keep only what the metrics need (no message text,
arguments with personal data left out).
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, Timestamps, UUIDPrimaryKey


class AIConversation(UUIDPrimaryKey, Timestamps, Base):
    """One chat thread. It belongs to one user and is never shown to anyone else."""

    __tablename__ = "ai_conversations"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Which assistant it was (order_support, ...): the same person can have
    # several, and each keeps its own history.
    assistant: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(120))

    __table_args__ = (
        Index("ix_ai_conversations_user_recent", "user_id", text("updated_at DESC")),
        # The retention job deletes by age.
        Index("ix_ai_conversations_updated", "updated_at"),
    )


class AIMessage(Base):
    """One item of conversation history, exactly as the Agents SDK hands it to
    a session (a user message, a model reply, a tool call or its output). Stored
    so the next message can continue the conversation."""

    __tablename__ = "ai_messages"

    # A sequence, not a UUID: history must come back in the order it was written.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"))
    item: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_ai_messages_conversation", "conversation_id", "id"),)


class AIRun(UUIDPrimaryKey, Base):
    """One answer: which agent, how long, how many tokens, how it ended.
    Feeds the success rate, latency, escalation and cost metrics."""

    __tablename__ = "ai_runs"

    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_conversations.id", ondelete="SET NULL"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    agent: Mapped[str] = mapped_column(String(60))  # the agent that gave the final answer
    model: Mapped[str] = mapped_column(String(100))
    # answered, input_blocked, output_blocked, max_turns, llm_error, rate_limited, timeout, error
    outcome: Mapped[str] = mapped_column(String(30))
    latency_ms: Mapped[int] = mapped_column(Integer)
    model_requests: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal("0"))
    error: Mapped[str | None] = mapped_column(String(200))  # exception class and a short message, never a secret
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_ai_runs_created", "created_at"),)


class AIToolCall(UUIDPrimaryKey, Base):
    """One tool call inside a run. "Incorrect tool calls" in the metrics are the
    rows with status invalid_arguments or not_allowed."""

    __tablename__ = "ai_tool_calls"

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_runs.id", ondelete="CASCADE"), index=True)
    tool: Mapped[str] = mapped_column(String(60))
    # ok, not_found, not_allowed, invalid_arguments, rejected, timeout, error
    status: Mapped[str] = mapped_column(String(30))
    # Ids only (an order id), never free text or personal details.
    arguments: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    duration_ms: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIApproval(UUIDPrimaryKey, Base):
    """An action an assistant may not take on its own say-so.

    Two kinds, one table:
    - confirmation: the customer confirms in the chat ("Add 2 x Paneer Tikka?").
      The paused agent run is kept in run_state, on the server only, and
      resumed once with the answer. Expires after a few minutes.
    - admin: support must approve (cancelling an order the restaurant already
      accepted). No agent run waits for it: an admin's decision may take
      hours, and executing it is deterministic, so the decision endpoint runs
      the existing service function itself. Expires after a day.

    Every row records who asked, which agent, what for, who decided, when,
    and what happened. A row is decided once: the decision locks it and only
    a PENDING row can be decided, so a double click can't execute twice.
    """

    __tablename__ = "ai_approvals"

    kind: Mapped[str] = mapped_column(String(20))  # confirmation, admin
    # PENDING, APPROVED, REJECTED, EXECUTED, FAILED, EXPIRED
    status: Mapped[str] = mapped_column(String(20), default="PENDING", server_default=text("'PENDING'"))
    action: Mapped[str] = mapped_column(String(40))  # cancel_order, refund_order, add_to_cart
    summary: Mapped[str] = mapped_column(String(300))  # written by code from real data, never by the model
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    requesting_agent: Mapped[str] = mapped_column(String(60))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_conversations.id", ondelete="SET NULL"))
    entity_type: Mapped[str] = mapped_column(String(30))  # order, menu_item
    entity_id: Mapped[uuid.UUID] = mapped_column()
    arguments: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    reason: Mapped[str | None] = mapped_column(String(300))  # the customer's reason, for support
    # confirmation only: the SDK tool call and the paused run (deleted once decided).
    call_id: Mapped[str | None] = mapped_column(String(100))
    run_state: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(String(500))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_ai_approvals_status_created", "status", "created_at"),
        Index("ix_ai_approvals_requested_by", "requested_by", text("created_at DESC")),
        # One pending admin request per action and order: asking again returns it.
        Index(
            "uq_ai_approvals_one_pending",
            "action",
            "entity_id",
            unique=True,
            postgresql_where=text("kind = 'admin' AND status = 'PENDING'"),
        ),
    )
