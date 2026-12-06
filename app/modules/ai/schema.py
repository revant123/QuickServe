import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Assistant = Literal[
    "general",
    "order_support",
    "customer_ordering",
    "rider_ops",
    "store_manager",
    "review_insights",
    "batching",
    "rider_help",
]


class PlaceIn(BaseModel):
    """The app's "Deliver to" choice. The customer could search anywhere anyway,
    so this grants nothing; it just tells the food assistant where to look."""

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    label: str = Field(min_length=1, max_length=120)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    # Leave out to start a new conversation; send it back to continue one.
    conversation_id: uuid.UUID | None = None
    assistant: Assistant = "order_support"
    place: PlaceIn | None = None
    # The order page the chat was opened from: a hint only, every tool still checks ownership.
    order_id: uuid.UUID | None = None
    # The store selected in the partner app: a hint only, every tool still checks the store is yours.
    store_id: uuid.UUID | None = None


class PendingOut(BaseModel):
    """Something waiting for the person's Confirm / No thanks."""

    id: uuid.UUID
    action: str  # add_to_cart, cancel_order, refund_order, reassign_trip, suspend_rider, pause_orders, ...
    summary: str  # "Add 2 x Paneer Tikka from Sharma Dhaba (₹150 each) to your cart?"
    expires_at: datetime


class ConfirmIn(BaseModel):
    approve: bool


class ActionOut(BaseModel):
    tool: str
    label: str  # "Checked the order"
    status: str  # ok, not_found, not_allowed, invalid_arguments, rejected, timeout, error


class ChatOut(BaseModel):
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    answer: str
    # answered, needs_confirmation, input_blocked, output_blocked, max_turns
    outcome: str
    actions: list[ActionOut]
    pending: list[PendingOut] = []


class SuggestionGroup(BaseModel):
    topic: str
    questions: list[str]


class AssistantInfo(BaseModel):
    id: Assistant
    title: str
    description: str
    # Questions this assistant answers well for this account's role, to tap instead of typing.
    suggestions: list[SuggestionGroup] = []


class StatusOut(BaseModel):
    configured: bool  # false: the endpoints answer 503 "AI isn't set up yet"
    offline: bool = False  # true: the offline demo answers (no AI model), and the chat says so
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


class ApprovalOut(BaseModel):
    """A request support must decide, for the admin inbox."""

    id: uuid.UUID
    action: str
    status: str
    summary: str
    reason: str | None
    requested_by: uuid.UUID
    requester_name: str
    requesting_agent: str
    entity_type: str
    entity_id: uuid.UUID
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    decision_note: str | None
    executed_at: datetime | None
    result: str | None
    expires_at: datetime
    created_at: datetime


class DecisionIn(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=300)


class AssistantActionOut(BaseModel):
    """A rider action an admin asked for through the assistant, for the audit list."""

    id: uuid.UUID
    action: str  # reassign_trip, suspend_rider
    status: str  # PENDING (waiting for their OK), EXECUTED, FAILED, REJECTED (they said no), EXPIRED
    summary: str  # exactly what the admin was asked to confirm
    reason: str | None
    requested_by: uuid.UUID
    requester_name: str
    entity_id: uuid.UUID  # the rider's user id
    decided_at: datetime | None
    executed_at: datetime | None
    result: str | None
    created_at: datetime
