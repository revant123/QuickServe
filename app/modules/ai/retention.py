"""Deleting old AI conversations: the worker's part of the AI module.

Kept apart from service.py on purpose. The Agents SDK and the OpenAI client
add about 60 MB to any process that imports them, and the worker and notifier
(which imports the worker's health check) have no use for them. On a 512 MB
Render instance running three processes, that difference decides whether the
site fits. This module imports only SQLAlchemy and the AI tables.
"""

from datetime import timedelta

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.session import transaction
from app.modules.ai.model import AIConversation


def purge_old_conversations(db, batch: int = 500) -> int:
    """Delete conversations untouched for AI_CONVERSATION_RETENTION_DAYS.
    Their messages go with them (ON DELETE CASCADE); runs stay, unlinked."""
    days = get_settings().ai_conversation_retention_days
    with transaction(db):
        cutoff = func.now() - timedelta(days=days)
        ids = select(AIConversation.id).where(AIConversation.updated_at < cutoff).limit(batch).scalar_subquery()
        return db.execute(delete(AIConversation).where(AIConversation.id.in_(ids))).rowcount
