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

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Numeric, String, func, text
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
    # answered, input_blocked, output_blocked, max_turns, llm_error, timeout, error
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
