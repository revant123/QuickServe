"""The AI assistant API: /api/v1/ai/*.

The chat endpoint is async: it waits seconds for the LLM, and an async
endpoint waits without tying up one of the server's worker threads. The
database session from the login check is closed before that wait, so a slow
model never holds a connection from the (small) pool; tools open their own.
"""

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import get_db
from app.modules.ai import catalog, conversations, provider
from app.modules.ai.schema import (
    AssistantInfo,
    ChatIn,
    ChatOut,
    ConversationDetail,
    ConversationOut,
    MessageOut,
    StatusOut,
)
from app.modules.auth.dependencies import get_current_user
from app.modules.users.model import User

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/status", response_model=StatusOut)
def status(user: User = Depends(get_current_user)):
    """Is the assistant set up, and which assistants may this account use?"""
    configured = provider.is_available()
    return StatusOut(
        configured=configured,
        provider=provider.provider_host() if configured else None,
        model=get_settings().ai_model if configured else None,
        assistants=[
            AssistantInfo(id=a.id, title=a.title, description=a.description) for a in catalog.for_role(user.role)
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
    return await service.chat(user_id, role, body.message, body.conversation_id, body.assistant)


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
