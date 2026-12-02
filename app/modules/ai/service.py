"""One chat turn: check limits, run the right agent, record what happened.

Flow (see README "Agentic AI"):
  router (JWT -> user) -> chat() -> limits -> conversation (owner-checked)
  -> Runner.run(agent, context=AIContext, session=history, model from provider)
  -> guardrails / tools -> record ai_runs + ai_tool_calls -> answer + actions
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import openai
from agents import (
    Agent,
    InputGuardrailTripwireTriggered,
    MaxTurnsExceeded,
    ModelBehaviorError,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    Runner,
)
from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.core.exceptions import Forbidden, NotFound, ServiceUnavailable, Unprocessable
from app.core.logging import log_event
from app.core.metrics import AI_COST_USD, AI_RUN_SECONDS, AI_RUNS, AI_TOKENS
from app.database.session import SessionLocal, transaction
from app.modules.ai import limits, provider
from app.modules.ai.agents.order_support import order_support
from app.modules.ai.context import AIContext
from app.modules.ai.guardrails import CARD_REPLY, UNVERIFIED_REPLY
from app.modules.ai.memory import ConversationMemory, text_of
from app.modules.ai.model import AIConversation, AIMessage, AIRun, AIToolCall
from app.modules.ai.schema import ActionOut, AssistantInfo, ChatOut
from app.modules.users.model import Role

log = logging.getLogger("quickserve.ai")


@dataclass(frozen=True)
class AssistantDef:
    id: str
    title: str
    description: str
    agent: Agent
    roles: frozenset[Role]


ASSISTANTS: dict[str, AssistantDef] = {
    "order_support": AssistantDef(
        "order_support",
        "Order help",
        "Where is my order, and why is it late?",
        order_support,
        frozenset({Role.CUSTOMER, Role.ADMIN}),
    ),
}

MAX_TURNS_REPLY = "That needed more steps than I'm allowed. Could you ask about one order at a time?"


def assistants_for(role: Role) -> list[AssistantInfo]:
    return [
        AssistantInfo(id=a.id, title=a.title, description=a.description) for a in ASSISTANTS.values() if role in a.roles
    ]


def _conversation(
    user_id: uuid.UUID, assistant: str, conversation_id: uuid.UUID | None, first_message: str
) -> uuid.UUID:
    with SessionLocal() as db, transaction(db):
        if conversation_id is not None:
            conv = db.get(AIConversation, conversation_id)
            # Someone else's conversation looks exactly like a missing one.
            if conv is None or conv.user_id != user_id or conv.assistant != assistant:
                raise NotFound("Conversation not found")
            conv.updated_at = func.now()
            return conv.id
        conv = AIConversation(user_id=user_id, assistant=assistant, title=first_message.strip()[:120])
        db.add(conv)
        db.flush()
        return conv.id


def _record(ctx: AIContext, agent: str, model: str, outcome: str, started: float, usage, error: str | None) -> None:
    s = get_settings()
    latency = time.monotonic() - started
    tokens_in = getattr(usage, "input_tokens", 0) or 0
    tokens_out = getattr(usage, "output_tokens", 0) or 0
    cost = (
        Decimal(tokens_in) * s.ai_price_input_per_million_usd + Decimal(tokens_out) * s.ai_price_output_per_million_usd
    ) / Decimal(1_000_000)
    with SessionLocal() as db, transaction(db):
        db.add(
            AIRun(
                id=ctx.run_id,
                conversation_id=ctx.conversation_id,
                user_id=ctx.user_id,
                agent=agent,
                model=model[:100],
                outcome=outcome,
                latency_ms=int(latency * 1000),
                model_requests=getattr(usage, "requests", 0) or 0,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cost_usd=cost,
                error=error,
            )
        )
        db.flush()  # the run row must exist before its tool calls reference it
        db.add_all([AIToolCall(run_id=ctx.run_id, **call) for call in ctx.tool_calls])
    AI_RUNS.labels(agent, outcome).inc()
    AI_RUN_SECONDS.labels(agent).observe(latency)
    AI_TOKENS.labels("input").inc(tokens_in)
    AI_TOKENS.labels("output").inc(tokens_out)
    AI_COST_USD.inc(float(cost))
    log_event(
        log,
        logging.INFO,
        "ai run",
        agent=agent,
        outcome=outcome,
        latency_ms=int(latency * 1000),
        tools=len(ctx.tool_calls),
        input_tokens=tokens_in,
        output_tokens=tokens_out,
    )


async def chat(
    user_id: uuid.UUID, role: Role, message: str, conversation_id: uuid.UUID | None, assistant: str
) -> ChatOut:
    settings = get_settings()
    spec = ASSISTANTS.get(assistant)
    if spec is None or role not in spec.roles:
        raise Forbidden("This assistant isn't available for your account")
    model = provider.get_model(settings)
    if model is None:
        raise ServiceUnavailable("The AI assistant isn't set up yet")
    message = message.strip()
    if not message:
        raise Unprocessable("Type a message")
    if len(message) > settings.ai_max_message_chars:
        raise Unprocessable(f"Keep messages under {settings.ai_max_message_chars} characters")
    limits.check_and_count(user_id)

    conv_id = await asyncio.to_thread(_conversation, user_id, assistant, conversation_id, message)
    ctx = AIContext(user_id=user_id, role=role, conversation_id=conv_id, run_id=uuid.uuid4())
    memory = ConversationMemory(conv_id, settings.ai_history_items)
    model_name = getattr(model, "model", type(model).__name__)
    started = time.monotonic()
    usage, error = None, None
    try:
        result = await asyncio.wait_for(
            Runner.run(
                spec.agent,
                message,
                context=ctx,
                session=memory,
                max_turns=settings.ai_max_turns,
                run_config=RunConfig(
                    model=model, workflow_name=f"quickserve.ai.{assistant}", trace_include_sensitive_data=False
                ),
            ),
            timeout=settings.ai_request_timeout_seconds,
        )
        usage = result.context_wrapper.usage
        answer, outcome = str(result.final_output), "answered"
        agent_name = result.last_agent.name
    except InputGuardrailTripwireTriggered:
        answer, outcome, agent_name = CARD_REPLY, "input_blocked", spec.agent.name
    except OutputGuardrailTripwireTriggered as exc:
        usage = exc.run_data.context_wrapper.usage if getattr(exc, "run_data", None) else None
        answer, outcome, agent_name = UNVERIFIED_REPLY, "output_blocked", spec.agent.name
    except MaxTurnsExceeded:
        answer, outcome, agent_name = MAX_TURNS_REPLY, "max_turns", spec.agent.name
    except (TimeoutError, openai.APIError, ModelBehaviorError) as exc:
        # The provider is down, slow, rate-limited, or sent something unusable.
        outcome = "timeout" if isinstance(exc, TimeoutError) else "llm_error"
        error = f"{type(exc).__name__}: {str(exc)[:150]}"
        await asyncio.to_thread(_record, ctx, spec.agent.name, model_name, outcome, started, usage, error)
        raise ServiceUnavailable("The AI assistant didn't respond. Please try again in a moment.") from None
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:150]}"
        await asyncio.to_thread(_record, ctx, spec.agent.name, model_name, "error", started, usage, error)
        raise
    if outcome != "answered":
        # Keep the canned reply in the history so the conversation still reads correctly.
        await memory.add_items([{"role": "assistant", "content": answer}])
    await asyncio.to_thread(_record, ctx, agent_name, model_name, outcome, started, usage, error)
    return ChatOut(
        conversation_id=conv_id,
        run_id=ctx.run_id,
        answer=answer,
        outcome=outcome,
        actions=[ActionOut(tool=a.tool, label=a.label, status=a.status) for a in ctx.actions],
    )


# ---------- Conversation history (plain sync functions for the router) ----------


def list_conversations(db, user_id: uuid.UUID, limit: int = 20) -> list[AIConversation]:
    return list(
        db.execute(
            select(AIConversation)
            .where(AIConversation.user_id == user_id)
            .order_by(AIConversation.updated_at.desc())
            .limit(limit)
        ).scalars()
    )


def get_conversation(
    db, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> tuple[AIConversation, list[tuple[str, str]]]:
    conv = db.get(AIConversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise NotFound("Conversation not found")
    items = db.execute(
        select(AIMessage.item).where(AIMessage.conversation_id == conv.id).order_by(AIMessage.id)
    ).scalars()
    return conv, [m for i in items if (m := text_of(i))]


def delete_conversation(db, user_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
    with transaction(db):
        conv = db.get(AIConversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise NotFound("Conversation not found")
        db.delete(conv)  # messages go with it (ON DELETE CASCADE); runs keep metrics, unlinked


def purge_old_conversations(db, batch: int = 500) -> int:
    """Delete conversations untouched for AI_CONVERSATION_RETENTION_DAYS (the worker calls this)."""
    days = get_settings().ai_conversation_retention_days
    with transaction(db):
        cutoff = func.now() - timedelta(days=days)
        ids = select(AIConversation.id).where(AIConversation.updated_at < cutoff).limit(batch).scalar_subquery()
        return db.execute(delete(AIConversation).where(AIConversation.id.in_(ids))).rowcount
