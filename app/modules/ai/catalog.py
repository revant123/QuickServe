"""Which assistants exist and who may use each. No SDK import here: the status
endpoint and the role check use this without loading the Agents SDK."""

from dataclasses import dataclass

from app.modules.users.model import Role


@dataclass(frozen=True)
class AssistantSpec:
    id: str
    title: str
    description: str
    roles: frozenset[Role]


ASSISTANTS: dict[str, AssistantSpec] = {
    # Phase 6: one assistant for everything the role may ask; it hands each
    # question to the right specialist (agents/orchestrator.py).
    "general": AssistantSpec(
        "general",
        "Ask QuickServe",
        "One assistant that passes your question to the right specialist",
        frozenset({Role.CUSTOMER, Role.STORE_OWNER, Role.ADMIN}),
    ),
    "order_support": AssistantSpec(
        "order_support",
        "Order help",
        "Where is my order, and why is it late?",
        frozenset({Role.CUSTOMER, Role.ADMIN}),
    ),
    "customer_ordering": AssistantSpec(
        "customer_ordering",
        "Food assistant",
        "Find something to eat, for your group and budget",
        frozenset({Role.CUSTOMER}),
    ),
    "rider_ops": AssistantSpec(
        "rider_ops",
        "Rider operations",
        "Which riders and deliveries need attention, and why",
        frozenset({Role.ADMIN}),
    ),
    "store_manager": AssistantSpec(
        "store_manager",
        "Store assistant",
        "Kitchen speed, what sells out, and quick changes to your store",
        frozenset({Role.STORE_OWNER, Role.ADMIN}),
    ),
    "review_insights": AssistantSpec(
        "review_insights",
        "Review insights",
        "What customers say about the food, in numbers",
        frozenset({Role.STORE_OWNER, Role.ADMIN}),
    ),
    "batching": AssistantSpec(
        "batching",
        "Batching",
        "What's waiting to go out, and which orders can share a rider",
        frozenset({Role.ADMIN}),
    ),
    # Riders: their own pay, trip and account. Read-only; the app's buttons do the rest.
    "rider_help": AssistantSpec(
        "rider_help",
        "Rider help",
        "Your pay, your current trip, and why offers aren't coming",
        frozenset({Role.RIDER}),
    ),
}


def for_role(role: Role) -> list[AssistantSpec]:
    return [a for a in ASSISTANTS.values() if role in a.roles]
