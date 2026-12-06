"""The AI assistant API: /api/v1/ai/*.

The chat endpoint is async: it waits seconds for the LLM, and an async
endpoint waits without tying up one of the server's worker threads. The
database session from the login check is closed before that wait, so a slow
model never holds a connection from the (small) pool; tools open their own.
"""

import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import Unprocessable
from app.database.session import get_db
from app.modules.ai import catalog, conversations, provider, rider_actions, suggestions
from app.modules.ai import requests as ai_requests
from app.modules.ai.context import Place
from app.modules.ai.schema import (
    ApprovalOut,
    AssistantActionOut,
    AssistantInfo,
    ChatIn,
    ChatOut,
    ConfirmIn,
    ConversationDetail,
    ConversationOut,
    DecisionIn,
    MessageOut,
    StatusOut,
    SuggestionGroup,
)
from app.modules.auth.dependencies import get_current_user, require_roles
from app.modules.delivery import batch_plan, ops_report
from app.modules.delivery.batch_plan import BatchingPreview
from app.modules.delivery.ops_report import RiderOpsReport
from app.modules.stores import insights as store_insights
from app.modules.stores.insights import StoreInsights
from app.modules.users.model import Role, User

router = APIRouter(prefix="/ai", tags=["ai"])
admin_only = require_roles(Role.ADMIN)


@router.get("/status", response_model=StatusOut)
def status(user: User = Depends(get_current_user)):
    """Is the assistant set up, and which assistants may this account use?"""
    configured = provider.is_available()
    offline = get_settings().ai_offline
    return StatusOut(
        configured=configured,
        offline=offline,
        provider=provider.provider_host() if configured and not offline else None,
        model=("offline-demo" if offline else get_settings().ai_model) if configured else None,
        assistants=[
            AssistantInfo(
                id=a.id,
                title=a.title,
                description=a.description,
                suggestions=[
                    SuggestionGroup(topic=g.topic, questions=list(g.questions))
                    for g in suggestions.for_assistant(a.id, user.role)
                ],
            )
            for a in catalog.for_role(user.role)
        ],
    )


@router.post("/chat", response_model=ChatOut)
async def chat(body: ChatIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Send a message; get the answer and the tool actions taken for it.

    503 when AI isn't set up or the provider is down, 429 at the hourly or
    daily limit, 403 for an assistant this account can't use.
    """
    # Imported here, not at the top: the Agents SDK costs ~60 MB of memory, and a
    # server where AI isn't set up (or not used yet) shouldn't pay for it.
    from app.modules.ai import service

    user_id, role = user.id, user.role
    db.close()  # give the connection back before waiting on the model
    place = Place(body.place.lat, body.place.lng, body.place.label) if body.place else None
    return await service.chat(
        user_id, role, body.message, body.conversation_id, body.assistant, place, body.order_id, body.store_id
    )


@router.post("/confirmations/{approval_id}", response_model=ChatOut)
async def confirm(
    approval_id: uuid.UUID, body: ConfirmIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """The customer's answer to a confirmation card (approve or not). The paused
    assistant run resumes once with it and replies. Only the customer who was
    asked can answer, only once, and only before it expires (409 otherwise)."""
    from app.modules.ai import service

    user_id, role = user.id, user.role
    db.close()
    return await service.confirm(user_id, role, approval_id, body.approve)


@router.get("/approvals", response_model=list[ApprovalOut], tags=["admin: ai"])
def approvals(
    status: str | None = Query(None, pattern="^(PENDING|APPROVED|REJECTED|EXECUTED|FAILED|EXPIRED)$"),
    db: Session = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Requests the assistants passed to support (cancelling an accepted order), newest first."""
    return [_approval_out(a, name) for a, name in ai_requests.admin_requests(db, status)]


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalOut, tags=["admin: ai"])
def decide(approval_id: uuid.UUID, body: DecisionIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Approve (the order is cancelled through the orders service, as support,
    and refunded) or reject. The customer is notified either way. A request is
    decided once: a second decision answers 409."""
    approval = ai_requests.decide(db, approval_id, admin, body.approve, body.note)
    return _approval_out(approval, db.get(User, approval.requested_by).name)


@router.get("/actions", response_model=list[AssistantActionOut], tags=["admin: ai"])
def assistant_actions(
    limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), _: User = Depends(admin_only)
):
    """Rider actions admins asked for through the assistant (taking a trip back,
    suspending a rider), newest first: what each was asked to confirm, who, and
    what happened. Every admin sees all of them."""
    return [
        AssistantActionOut.model_validate(
            {
                **{c: getattr(a, c) for c in AssistantActionOut.model_fields if c != "requester_name"},
                "requester_name": name,
            }
        )
        for a, name in rider_actions.history(db, limit)
    ]


@router.get("/insights/riders", response_model=RiderOpsReport, tags=["admin: ai"])
def rider_insights(db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """What needs attention right now: riders whose app stopped reporting on a
    delivery, trips running late, READY orders waiting for a rider, open alerts.
    Computed from the database (no AI involved), so it works without an AI key."""
    return ops_report.build(db)


@router.get("/insights/batching", response_model=BatchingPreview, tags=["admin: ai"])
def batching_insights(db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """What's waiting to go out: READY orders with no batch, the trips the planner
    would group them into now (and whether dispatch sends each now or waits for a
    partner), batches waiting for a rider, free riders by bag size, and the
    batching settings. The real planner, run without writing (no AI involved)."""
    return batch_plan.preview(db)


@router.get("/insights/store/{store_id}", response_model=StoreInsights, tags=["partners"])
def store_insights_page(
    store_id: uuid.UUID,
    days: int = Query(7, description="7, 14 or 30"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """A store's preparation times, sold-out dishes and what reviews complain
    about, computed from the database (no AI involved). The store's own managers
    or an admin; 403 for anyone else."""
    if days not in (7, 14, 30):
        raise Unprocessable("days must be 7, 14 or 30")
    return store_insights.build(db, store_id, user, days)


def _approval_out(a, name: str) -> ApprovalOut:
    return ApprovalOut.model_validate(
        {**{c: getattr(a, c) for c in ApprovalOut.model_fields if c != "requester_name"}, "requester_name": name}
    )


@router.get("/conversations", response_model=list[ConversationOut])
def my_conversations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Your own conversations, most recent first."""
    return conversations.list_conversations(db, user.id)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def conversation(conversation_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    conv, messages = conversations.get_conversation(db, user.id, conversation_id)
    return ConversationDetail(
        **ConversationOut.model_validate(conv, from_attributes=True).model_dump(),
        messages=[MessageOut(role=r, text=t) for r, t in messages],
    )


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """Delete a conversation and its messages now (they'd be deleted after 30 days anyway)."""
    conversations.delete_conversation(db, user.id, conversation_id)
    return Response(status_code=204)
