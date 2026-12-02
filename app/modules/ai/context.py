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


@dataclass
class AIContext:
    user_id: uuid.UUID
    role: Role
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    # Filled in during the run. `facts` is every tool result as text: the output
    # guardrail checks that each rupee amount in the answer appears in one.
    facts: list[str] = field(default_factory=list)
    actions: list[ToolAction] = field(default_factory=list)
    # Written to ai_tool_calls with the run, in one transaction at the end.
    tool_calls: list[dict] = field(default_factory=list)
