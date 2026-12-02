"""Reading and deleting conversations. No SDK import (see retention.py)."""

import uuid

from sqlalchemy import select

from app.core.exceptions import NotFound
from app.database.session import transaction
from app.modules.ai.model import AIConversation, AIMessage


def text_of(item: dict) -> tuple[str, str] | None:
    """(role, text) for a user or assistant message, None for tool traffic.
    Used to show a conversation's history in the app."""
    role = item.get("role")
    if role not in ("user", "assistant"):
        return None
    content = item.get("content")
    if isinstance(content, str):
        return role, content
    parts = [
        c.get("text", "")
        for c in content or []
        if isinstance(c, dict) and c.get("type") in ("input_text", "output_text")
    ]
    text = "".join(parts).strip()
    return (role, text) if text else None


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
