"""Conversation history for the Agents SDK, stored in QuickServe's own table.

The SDK asks a "session" for earlier items before each run and hands it the
new ones afterwards. Its ready-made SQLAlchemy session needs an async engine
and creates its own tables; this one uses the app's normal (sync) sessions in
a worker thread and the ai_messages table that Alembic manages, so retention
and deletion stay under our control.
"""

import asyncio
import uuid

from agents.memory.session import SessionABC
from sqlalchemy import delete, select

from app.database.session import SessionLocal, transaction
from app.modules.ai.model import AIMessage


class ConversationMemory(SessionABC):
    session_settings = None

    def __init__(self, conversation_id: uuid.UUID, max_items: int):
        self.session_id = str(conversation_id)
        self.conversation_id = conversation_id
        self.max_items = max_items

    def _get(self, limit: int | None) -> list[dict]:
        n = min(limit or self.max_items, self.max_items)
        with SessionLocal() as db:
            rows = db.execute(
                select(AIMessage.item)
                .where(AIMessage.conversation_id == self.conversation_id)
                .order_by(AIMessage.id.desc())
                .limit(n)
            ).scalars()
            items = list(rows)[::-1]
        # Never start the history halfway through a tool exchange: a tool output
        # without the call that asked for it confuses the model (and some APIs refuse it).
        while items and items[0].get("type") == "function_call_output":
            items.pop(0)
        return items

    def _add(self, items: list[dict]) -> None:
        with SessionLocal() as db, transaction(db):
            db.add_all([AIMessage(conversation_id=self.conversation_id, item=_plain(i)) for i in items])

    def _pop(self) -> dict | None:
        with SessionLocal() as db, transaction(db):
            row = db.execute(
                select(AIMessage)
                .where(AIMessage.conversation_id == self.conversation_id)
                .order_by(AIMessage.id.desc())
                .limit(1)
                .with_for_update()
            ).scalar_one_or_none()
            if row is None:
                return None
            item = row.item
            db.delete(row)
            return item

    def _clear(self) -> None:
        with SessionLocal() as db, transaction(db):
            db.execute(delete(AIMessage).where(AIMessage.conversation_id == self.conversation_id))

    async def get_items(self, limit: int | None = None) -> list:
        return await asyncio.to_thread(self._get, limit)

    async def add_items(self, items: list) -> None:
        if items:
            await asyncio.to_thread(self._add, items)

    async def pop_item(self):
        return await asyncio.to_thread(self._pop)

    async def clear_session(self) -> None:
        await asyncio.to_thread(self._clear)


def _plain(item) -> dict:
    """SDK items may be pydantic models or dicts; JSONB needs plain JSON."""
    if hasattr(item, "model_dump"):
        return item.model_dump(mode="json", exclude_none=True)
    return dict(item)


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
