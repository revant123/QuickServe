import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Assistant = Literal["order_support"]


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    # Leave out to start a new conversation; send it back to continue one.
    conversation_id: uuid.UUID | None = None
    assistant: Assistant = "order_support"


class ActionOut(BaseModel):
    tool: str
    label: str  # "Checked the order"
    status: str  # ok, not_found, not_allowed, invalid_arguments, rejected, timeout, error


class ChatOut(BaseModel):
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    answer: str
    # answered, input_blocked, output_blocked, max_turns
    outcome: str
    actions: list[ActionOut]


class AssistantInfo(BaseModel):
    id: Assistant
    title: str
    description: str


class StatusOut(BaseModel):
    configured: bool  # false: the endpoints answer 503 "AI isn't set up yet"
    provider: str | None  # host name only, e.g. generativelanguage.googleapis.com
    model: str | None
    assistants: list[AssistantInfo]  # the ones this account may use


class ConversationOut(BaseModel):
    id: uuid.UUID
    assistant: str
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]
