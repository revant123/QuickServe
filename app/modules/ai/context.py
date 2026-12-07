"""Who is asking, decided by the server, and what happened during this answer.

Every tool reads the caller from here, never from its arguments: a model that
writes "customer_id": "someone-else" into a tool call has nowhere to put it.
"""

import uuid
from dataclasses import dataclass, field

from app.modules.users.model import Role


@dataclass
class ToolAction:
    """One tool call as the dashboard shows it: "Checked your order: done"."""

    tool: str
    label: str
    status: str  # ok, not_found, not_allowed, invalid_arguments, timeout, error


@dataclass(frozen=True)
class Place:
    """Where the customer wants food delivered (the app's "Deliver to")."""

    lat: float
    lng: float
    label: str


@dataclass(frozen=True)
class Confirmation:
    """What a paused tool call would do, written by code for the person to confirm."""

    action: str  # cancel_order, refund_order, add_to_cart, reassign_trip, suspend_rider
    entity_type: str  # order, menu_item, rider
    entity_id: uuid.UUID
    summary: str
    # What to keep in ai_approvals.arguments (ids only). None: the tool's own id arguments.
    arguments: dict | None = None


@dataclass(frozen=True)
class Approved:
    """What the person approved, from the server's record (ai_approvals), handed
    to the resumed run. A tool that changes something important checks this as
    well as the SDK's approval: it acts only on the exact action and entity
    the person saw, once."""

    action: str
    entity_id: uuid.UUID


@dataclass
class AIContext:
    user_id: uuid.UUID
    role: Role
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    # From the app, not the model: the delivery place, and the order the chat was opened from.
    place: Place | None = None
    order_hint: uuid.UUID | None = None
    store_hint: uuid.UUID | None = None  # the store selected in the partner app
    # Filled in during the run. `facts` is every tool result as text: the output
    # guardrail checks that each rupee amount in the answer appears in one.
    facts: list[str] = field(default_factory=list)
    actions: list[ToolAction] = field(default_factory=list)
    # Written to ai_tool_calls with the run, in one transaction at the end.
    tool_calls: list[dict] = field(default_factory=list)
    # Set only on a run resumed after the person said yes (service.confirm).
    approved: Approved | None = None
    # The specialist the general assistant handed off to, so a run that fails after
    # a handoff is logged against the agent that was actually working.
    handled_by: str | None = None
    # Usage from the entry agent's first try when the service did a handoff it only
    # announced (service._handoff_anyway): still counted in the run's tokens.
    spent: object | None = None

    def take_approval(self, action: str, entity_id: uuid.UUID) -> bool:
        """True once, if the person approved exactly this action on this entity."""
        if self.approved is not None and (self.approved.action, self.approved.entity_id) == (action, entity_id):
            self.approved = None
            return True
        return False
