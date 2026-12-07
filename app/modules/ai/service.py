"""One chat turn: check limits, run the right agent, record what happened.

Flow (see README "Agentic AI"):
  router (JWT -> user) -> chat() -> limits -> conversation (owner-checked)
  -> Runner.run(agent, context=AIContext, session=history, model from provider)
  -> guardrails / tools -> record ai_runs + ai_tool_calls -> answer + actions

When a tool needs the person's confirmation (a customer adding to the cart
or cancelling; an admin suspending a rider), the SDK pauses the run and
returns an "interruption". The paused run is saved in ai_approvals, on the
server only; the person sees a Confirm / No thanks card; confirm() loads the
run, records the answer, and resumes it once. The resumed run also carries
what was approved (AIContext.approved), from the server's record.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from datetime import timedelta
from decimal import Decimal

import openai
from agents import (
    Agent,
    Handoff,
    InputGuardrailTripwireTriggered,
    MaxTurnsExceeded,
    ModelBehaviorError,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    Runner,
    RunState,
)
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.exceptions import Conflict, Forbidden, NotFound, ServiceUnavailable, Unprocessable
from app.core.logging import log_event
from app.core.metrics import AI_COST_USD, AI_RUN_SECONDS, AI_RUNS, AI_TOKENS
from app.database.session import SessionLocal, transaction
from app.modules.ai import catalog, limits, provider, routing
from app.modules.ai.agents.batching import batching
from app.modules.ai.agents.customer_ordering import customer_ordering
from app.modules.ai.agents.orchestrator import ENTRY, LABELS
from app.modules.ai.agents.order_support import order_support
from app.modules.ai.agents.review_insights import review_insights
from app.modules.ai.agents.rider_help import rider_help
from app.modules.ai.agents.rider_ops import rider_ops
from app.modules.ai.agents.store_manager import store_manager
from app.modules.ai.context import AIContext, Approved, Place, ToolAction
from app.modules.ai.guardrails import CARD_REPLY, UNVERIFIED_REPLY, UNVERIFIED_REPLY_ADMIN
from app.modules.ai.house_rules import add_house_rules
from app.modules.ai.memory import ConversationMemory
from app.modules.ai.model import AIApproval, AIConversation, AIRun, AIToolCall
from app.modules.ai.portable import make_portable
from app.modules.ai.requests import CONFIRMATION_MINUTES
from app.modules.ai.schema import ActionOut, ChatOut, PendingOut
from app.modules.ai.tools import batching_tools, customer_tools, rider_tools, store_tools, support_tools
from app.modules.menu.repository import db_now
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.ai")

GENERAL = "general"  # the entry agent for the person's role (orchestrator.py)
# The agent behind each assistant in catalog.ASSISTANTS.
AGENTS: dict[str, Agent] = {
    "order_support": order_support,
    "customer_ordering": customer_ordering,
    "rider_ops": rider_ops,
    "store_manager": store_manager,
    "review_insights": review_insights,
    "batching": batching,
    "rider_help": rider_help,
}
# No tool schema a provider might refuse (Groq: "'required' present but 'properties' is missing").
make_portable(*AGENTS.values(), *ENTRY.values())
add_house_rules(*AGENTS.values(), *ENTRY.values())
# Tools that pause for the person's confirmation, and how to describe each paused call.
CONFIRMABLE = {
    **support_tools.CONFIRMABLE,
    **customer_tools.CONFIRMABLE,
    **rider_tools.CONFIRMABLE,
    **store_tools.CONFIRMABLE,
    **batching_tools.CONFIRMABLE,
}
BUSY_REPLY = "The assistant is busy right now. Please try again in a few seconds."
STATE_VERSION = 1  # bump if a saved run's format changes (the SDK recommends a marker)

# Importing this module loads the SDK; set its tracing switch now.
provider.configure_sdk()

MAX_TURNS_REPLY = "That needed more steps than I'm allowed. Could you ask about one thing at a time?"
DECLINED = "They chose not to go ahead, so nothing was done."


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
            # A new message replaces any confirmation still waiting in this chat.
            db.execute(
                update(AIApproval)
                .where(
                    AIApproval.conversation_id == conv.id,
                    AIApproval.kind == "confirmation",
                    AIApproval.status == "PENDING",
                )
                .values(status="EXPIRED", run_state=None, result="Superseded by a new message")
            )
            return conv.id
        conv = AIConversation(user_id=user_id, assistant=assistant, title=first_message.strip()[:120])
        db.add(conv)
        db.flush()
        return conv.id


def provider_message(exc: BaseException) -> str:
    """What the provider said. Gemini sends its error as a JSON list
    ([{"error": {...}}]); the OpenAI client only reads {"error": {...}}, so for
    Gemini the exception text is just "Error code: 400" and the reason is in .body."""
    body = getattr(exc, "body", None)
    errors = body if isinstance(body, list) else [body]
    messages = [
        f"{e['error'].get('status', '')} {e['error'].get('message', '')}".strip()
        for e in errors
        if isinstance(e, dict) and isinstance(e.get("error"), dict)
    ]
    if messages:
        return f"{exc}: " + "; ".join(messages)
    if body and not isinstance(body, dict | list):
        return f"{exc}: {str(body)[:300]}"
    return str(exc)


def _count(usage, spent, name: str) -> int:
    """This run's tokens or requests, plus any spent on a first try (a rescued handoff)."""
    return sum(getattr(u, name, 0) or 0 for u in (usage, spent))


def _record(ctx: AIContext, agent: str, model: str, outcome: str, started: float, usage, error: str | None) -> None:
    s = get_settings()
    latency = time.monotonic() - started
    tokens_in = _count(usage, ctx.spent, "input_tokens")
    tokens_out = _count(usage, ctx.spent, "output_tokens")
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
                model_requests=_count(usage, ctx.spent, "requests"),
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
        error=error,
    )


def _save_confirmation(ctx: AIContext, assistant: str, agent_name: str, item, state_text: str) -> PendingOut:
    """Store the paused run and the sentence the customer will confirm."""
    args = json.loads(item.arguments or "{}")
    with SessionLocal() as db, transaction(db):
        user = db.get(User, ctx.user_id)
        conf = CONFIRMABLE[item.name](db, user, item.name, args)
        saved = {
            "v": STATE_VERSION,
            "assistant": assistant,
            "place": ctx.place.__dict__ if ctx.place else None,
            "order_hint": str(ctx.order_hint) if ctx.order_hint else None,
            "store_hint": str(ctx.store_hint) if ctx.store_hint else None,
            "state": state_text,
        }
        approval = AIApproval(
            kind="confirmation",
            action=conf.action,
            summary=conf.summary,
            requested_by=user.id,
            requesting_agent=agent_name,
            conversation_id=ctx.conversation_id,
            entity_type=conf.entity_type,
            entity_id=conf.entity_id,
            arguments=conf.arguments
            if conf.arguments is not None
            else {k: v for k, v in args.items() if k in ("order_id", "menu_item_id", "quantity", "store_id")},
            reason=(str(args.get("reason") or "")[:300] or None),
            call_id=item.call_id,
            run_state=json.dumps(saved),
            expires_at=db_now(db) + timedelta(minutes=CONFIRMATION_MINUTES),
        )
        db.add(approval)
        db.flush()
        return PendingOut(id=approval.id, action=conf.action, summary=conf.summary, expires_at=approval.expires_at)


async def _run(assistant: str, agent: Agent, run_input, ctx: AIContext, memory: ConversationMemory, model) -> ChatOut:
    """Run (or resume) an agent and turn every way it can end into a ChatOut."""
    settings = get_settings()
    model_name = getattr(model, "model", type(model).__name__)
    started = time.monotonic()
    usage, error, pending = None, None, []
    agent_name = agent.name
    try:
        result = await asyncio.wait_for(
            Runner.run(
                agent,
                run_input,
                context=None if isinstance(run_input, RunState) else ctx,
                session=memory,
                max_turns=settings.ai_max_turns,
                run_config=RunConfig(
                    model=model, workflow_name=f"quickserve.ai.{assistant}", trace_include_sensitive_data=False
                ),
            ),
            timeout=settings.ai_request_timeout_seconds,
        )
        usage = result.context_wrapper.usage
        agent_name = result.last_agent.name
        if result.interruptions:
            # One tool call per turn (parallel_tool_calls=False), so one interruption.
            item = result.interruptions[0]
            state_text = result.to_state().to_string(context_serializer=lambda c: {"user_id": str(c.user_id)})
            pending = [await asyncio.to_thread(_save_confirmation, ctx, assistant, agent_name, item, state_text)]
            answer, outcome = pending[0].summary, "needs_confirmation"
        else:
            answer, outcome = str(result.final_output), "answered"
            target = _missed_handoff(assistant, agent, run_input, ctx, answer)
            if target is not None:
                return await _handoff_anyway(assistant, agent, target, run_input, ctx, memory, model, usage)
    except InputGuardrailTripwireTriggered:
        answer, outcome = CARD_REPLY, "input_blocked"
    except OutputGuardrailTripwireTriggered as exc:
        usage = exc.run_data.context_wrapper.usage if getattr(exc, "run_data", None) else None
        # "Let me find something for four under ₹800, transferring you…" from the
        # entry agent quotes the person's budget, and no tool has said 800 yet.
        said = str(exc.guardrail_result.agent_output)
        target = _missed_handoff(assistant, agent, run_input, ctx, said) if ctx.handled_by is None else None
        if target is not None:
            return await _handoff_anyway(assistant, agent, target, run_input, ctx, memory, model, usage)
        # Which numbers had no tool behind them: numbers only, never the answer text.
        log_event(
            log,
            logging.WARNING,
            "ai output blocked",
            agent=ctx.handled_by or agent_name,
            guardrail=exc.guardrail_result.guardrail.get_name(),
            ungrounded=exc.guardrail_result.output.output_info,
        )
        answer = UNVERIFIED_REPLY_ADMIN if ctx.role is Role.ADMIN else UNVERIFIED_REPLY
        outcome = "output_blocked"
        agent_name = ctx.handled_by or agent_name
    except MaxTurnsExceeded:
        answer, outcome = MAX_TURNS_REPLY, "max_turns"
        agent_name = ctx.handled_by or agent_name
    except (TimeoutError, openai.APIError, ModelBehaviorError) as exc:
        # The provider is down, slow, rate-limited, or sent something unusable.
        busy = isinstance(exc, openai.RateLimitError)
        outcome = "timeout" if isinstance(exc, TimeoutError) else "rate_limited" if busy else "llm_error"
        detail = provider_message(exc)
        error = f"{type(exc).__name__}: {detail[:150]}"
        # The provider's own words ("API key not valid", "Unknown name ...") are what
        # an operator needs, and they live only in this exception. They come from the
        # provider's response body: no key or prompt in it.
        log_event(
            log,
            logging.WARNING,
            "ai provider error",
            agent=ctx.handled_by or agent_name,
            error_type=type(exc).__name__,
            status=getattr(exc, "status_code", None),
            detail=detail[:500],
        )
        await asyncio.to_thread(_record, ctx, ctx.handled_by or agent_name, model_name, outcome, started, usage, error)
        if busy:  # free tiers allow few tokens a minute; it clears in seconds
            raise ServiceUnavailable(BUSY_REPLY) from None
        raise ServiceUnavailable("The AI assistant didn't respond. Please try again in a moment.") from None
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:150]}"
        await asyncio.to_thread(_record, ctx, ctx.handled_by or agent_name, model_name, "error", started, usage, error)
        raise
    if outcome not in ("answered", "needs_confirmation"):
        # Keep the canned reply in the history so the conversation still reads correctly.
        await memory.add_items([{"role": "assistant", "content": answer}])
    await asyncio.to_thread(_record, ctx, agent_name, model_name, outcome, started, usage, error)
    return ChatOut(
        conversation_id=ctx.conversation_id,
        run_id=ctx.run_id,
        answer=answer,
        outcome=outcome,
        actions=[ActionOut(tool=a.tool, label=a.label, status=a.status) for a in ctx.actions],
        pending=pending,
    )


_PROMISE = re.compile(
    r"\b(transferr?ing|transfer you|connect(ing)? you|pass(ing)? you|hand(ing)? you|one moment|let me (check|connect|transfer))\b",
    re.IGNORECASE,
)


def _missed_handoff(assistant: str, agent: Agent, run_input, ctx: AIContext, answer: str) -> Agent | None:
    """The specialist the general assistant should have handed off to but didn't.

    Found on the live site: asked "Find biryani near me", the entry agent replied
    "Transferring to customer ordering…" and called nothing, which the SDK treats
    as the final answer. Only the entry agent of the general assistant, only a
    first try (not a resumed run), only when it called no tool and no handoff,
    and only when the message or its own reply clearly names a specialist this
    role can reach. Greetings and "what can you do?" stay as they are."""
    if assistant != GENERAL or agent not in ENTRY.values() or isinstance(run_input, RunState) or ctx.tool_calls:
        return None
    reachable = {h.agent_name: h for h in agent.handoffs if isinstance(h, Handoff)}
    name = routing.pick(str(run_input), set(reachable))
    if name is None and _PROMISE.search(answer):
        name = routing.named(answer, set(reachable)) or routing.pick(answer, set(reachable))
    return AGENTS.get(name) if name else None


async def _handoff_anyway(
    assistant: str,
    entry: Agent,
    specialist: Agent,
    message: str,
    ctx: AIContext,
    memory: ConversationMemory,
    model,
    usage,
) -> ChatOut:
    """Do the handoff the entry agent only announced: drop its reply (and the
    message, which the specialist's run stores again) from the conversation, show
    and log the handoff like a real one, and let the specialist answer. The tokens
    the first try used still count towards the run."""
    for _ in range(6):  # the reply, any reasoning items, then the person's message
        item = await memory.pop_item()
        if item is None or (isinstance(item, dict) and item.get("role") == "user"):
            break
    tool = f"transfer_to_{specialist.name}"
    ctx.handled_by = specialist.name
    ctx.actions.append(ToolAction(tool=tool, label=LABELS[specialist.name], status="ok"))
    ctx.tool_calls.append({"tool": tool, "status": "ok", "arguments": {}, "duration_ms": 0, "error": None})
    ctx.spent = usage
    log_event(log, logging.INFO, "ai handoff rescued", entry=entry.name, to=specialist.name)
    return await _run(assistant, specialist, message, ctx, memory, model)


def _ready(assistant: str, role: Role):
    spec = catalog.ASSISTANTS.get(assistant)
    if spec is None or role not in spec.roles:
        raise Forbidden("This assistant isn't available for your account")
    model = provider.get_model(get_settings())
    if model is None:
        raise ServiceUnavailable("The AI assistant isn't set up yet")
    return agent_for(assistant, role), model


def agent_for(assistant: str, role: Role) -> Agent:
    """The agent a run starts with: the role's entry agent for the general
    assistant (it hands off to specialists), else the specialist itself. A paused
    run is resumed from the same agent, and the SDK finds the specialist that was
    working through the entry agent's handoffs."""
    return ENTRY[role] if assistant == GENERAL else AGENTS[assistant]


async def chat(
    user_id: uuid.UUID,
    role: Role,
    message: str,
    conversation_id: uuid.UUID | None,
    assistant: str,
    place: Place | None = None,
    order_hint: uuid.UUID | None = None,
    store_hint: uuid.UUID | None = None,
) -> ChatOut:
    settings = get_settings()
    agent, model = _ready(assistant, role)
    message = message.strip()
    if not message:
        raise Unprocessable("Type a message")
    if len(message) > settings.ai_max_message_chars:
        raise Unprocessable(f"Keep messages under {settings.ai_max_message_chars} characters")
    limits.check_and_count(user_id)

    conv_id = await asyncio.to_thread(_conversation, user_id, assistant, conversation_id, message)
    ctx = AIContext(
        user_id=user_id,
        role=role,
        conversation_id=conv_id,
        run_id=uuid.uuid4(),
        place=place,
        order_hint=order_hint,
        store_hint=store_hint,
    )
    memory = ConversationMemory(conv_id, settings.ai_history_items)
    return await _run(assistant, agent, message, ctx, memory, model)


def _consume(user_id: uuid.UUID, approval_id: uuid.UUID, approve: bool) -> tuple[dict, uuid.UUID, str, Approved]:
    """Take the paused run out of the row, atomically: only the person who was
    asked, only once, only before it expires."""
    with SessionLocal() as db:
        with transaction(db):
            row = db.execute(
                select(AIApproval)
                .where(AIApproval.id == approval_id, AIApproval.kind == "confirmation")
                .with_for_update()
            ).scalar_one_or_none()
            if row is None or row.requested_by != user_id:
                raise NotFound("Nothing to confirm")
            if row.status != "PENDING":
                raise Conflict("This was already answered")
            expired = row.expires_at <= db_now(db)
            saved = None
            if expired:
                row.status, row.run_state = "EXPIRED", None
            else:
                saved = json.loads(row.run_state)
                row.status = "APPROVED" if approve else "REJECTED"
                row.decided_by, row.decided_at, row.run_state = user_id, func.now(), None
            conversation_id, call_id = row.conversation_id, row.call_id
            approved = Approved(action=row.action, entity_id=row.entity_id)
        if expired:
            raise Conflict("This took too long to confirm. Ask the assistant again.")
        if conversation_id is None:
            raise Conflict("That conversation was deleted.")
        return saved, conversation_id, call_id, approved


def _finish(approval_id: uuid.UUID, ctx: AIContext, approved: bool) -> None:
    """Record what the resumed tool call did."""
    if not approved:
        return
    calls = [c for c in ctx.tool_calls if c["tool"] in CONFIRMABLE]
    with SessionLocal() as db, transaction(db):
        row = db.get(AIApproval, approval_id)
        row.executed_at = func.now()
        if calls and calls[0]["status"] == "ok":
            row.status, row.result = "EXECUTED", "Done"
        else:
            row.status = "FAILED"
            row.result = ((calls[0]["error"] if calls else None) or "The action didn't run")[:500]


async def confirm(user_id: uuid.UUID, role: Role, approval_id: uuid.UUID, approve: bool) -> ChatOut:
    saved, conversation_id, call_id, approved = await asyncio.to_thread(_consume, user_id, approval_id, approve)
    assistant = saved["assistant"]
    agent, model = _ready(assistant, role)
    place = Place(**saved["place"]) if saved.get("place") else None
    hint = uuid.UUID(saved["order_hint"]) if saved.get("order_hint") else None
    store_hint = uuid.UUID(saved["store_hint"]) if saved.get("store_hint") else None
    # A fresh context from the server's records: nothing in the saved run decides who this is.
    ctx = AIContext(
        user_id=user_id,
        role=role,
        conversation_id=conversation_id,
        run_id=uuid.uuid4(),
        place=place,
        order_hint=hint,
        store_hint=store_hint,
        approved=approved if approve else None,
    )
    state = await RunState.from_string(agent, saved["state"], context_override=ctx)
    item = next((i for i in state.get_interruptions() if i.call_id == call_id), None)
    if item is None:
        raise Conflict("This can't be resumed any more. Ask the assistant again.")
    if approve:
        state.approve(item)
    else:
        state.reject(item, rejection_message=DECLINED)
    memory = ConversationMemory(conversation_id, get_settings().ai_history_items)
    out = await _run(assistant, agent, state, ctx, memory, model)
    await asyncio.to_thread(_finish, approval_id, ctx, approve)
    return out
