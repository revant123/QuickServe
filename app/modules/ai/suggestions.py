"""Suggested questions: the list people can tap instead of typing.

Each question is one the assistant answers correctly with the tools it has
(tests/test_ai_suggestions.py runs every one and checks the tool it reaches).
They're grouped by what people ask most on each side of a food delivery app:

- customers: where is my order and why is it late, cancelling, refunds, missing
  items; then finding food for a budget, a group or a time limit, and offers;
- store owners: how the store is doing, live orders, kitchen speed, what sells
  out, what reviews say, pausing orders;
- admins (operations): what needs attention now, riders on the road, what's
  waiting to go out and what can share a rider, complaints by store;
- riders: what to do next on the trip, why offers aren't coming, today's and
  this week's pay and how it's worked out, rating and online status.

Questions that need a name the app can't know in advance (a dish, a store, a
rider code) aren't here: people type those. No SDK import, like catalog.py.
"""

from dataclasses import dataclass

from app.modules.users.model import Role


@dataclass(frozen=True)
class Group:
    topic: str
    questions: tuple[str, ...]


CUSTOMER, OWNER, ADMIN, RIDER = Role.CUSTOMER, Role.STORE_OWNER, Role.ADMIN, Role.RIDER

# ---------- Customers ----------
CUSTOMER_ORDERS = Group(
    "Your orders",
    (
        "Where is my latest order?",
        "Why is my order late?",
        "Show my recent orders",
        "Can I still cancel my order?",
        "I want a refund for my last order",
        "Something was missing from my order",
    ),
)
CUSTOMER_FOOD = Group(
    "Find food",
    (
        "Veg food for two under ₹300",
        "What can I get in under 30 minutes?",
        "Find biryani near me",
        "Something for four under ₹800",
        "Any offers today?",
    ),
)

# ---------- Store owners ----------
OWNER_TODAY = Group(
    "Today",
    (
        "How are my orders right now?",
        "How did my store do this week?",
    ),
)
OWNER_KITCHEN = Group(
    "Kitchen and menu",
    (
        "How fast is my kitchen this week?",
        "What keeps selling out?",
        "Which dishes are switched off?",
    ),
)
OWNER_REVIEWS = Group(
    "Reviews",
    (
        "What do customers complain about most?",
        "What's my rating this month?",
    ),
)
OWNER_CHANGES = Group(
    "Quick changes (asks you first)",
    (
        "Pause orders for now",
        "Start taking orders again",
    ),
)

# ---------- Admins ----------
ADMIN_NOW = Group(
    "Right now",
    (
        "What needs attention right now?",
        "Which riders are on a delivery?",
        "How many riders are free right now?",
        "Any open rider alerts?",
    ),
)
ADMIN_DISPATCH = Group(
    "Dispatch",
    (
        "What's waiting to go out?",
        "Can the waiting orders go together?",
    ),
)
ADMIN_REVIEWS = Group(
    "Stores and reviews",
    (
        "Which stores get the most complaints about cold food?",
        "Which stores have complaints about late delivery?",
        "What do customers say about riders?",
    ),
)

# ---------- Riders ----------
RIDER_PAY = Group(
    "Pay",
    (
        "What did I earn today?",
        "How much did I earn this week?",
        "How is my pay worked out?",
        "Show my last few deliveries",
    ),
)
RIDER_NOW = Group(
    "Right now",
    (
        "What should I do next?",
        "Do I have an offer waiting?",
        "Why am I not getting orders?",
    ),
)
RIDER_ACCOUNT = Group(
    "My account",
    (
        "What's my rating?",
        "Am I showing as online?",
    ),
)

SUGGESTIONS: dict[str, dict[Role, tuple[Group, ...]]] = {
    "general": {
        CUSTOMER: (CUSTOMER_ORDERS, CUSTOMER_FOOD),
        OWNER: (OWNER_TODAY, OWNER_KITCHEN, OWNER_REVIEWS, OWNER_CHANGES),
        ADMIN: (ADMIN_NOW, ADMIN_DISPATCH, ADMIN_REVIEWS),
    },
    "order_support": {CUSTOMER: (CUSTOMER_ORDERS,)},  # admins look orders up by id
    "customer_ordering": {CUSTOMER: (CUSTOMER_FOOD,)},
    "rider_ops": {ADMIN: (ADMIN_NOW,)},
    "store_manager": {OWNER: (OWNER_TODAY, OWNER_KITCHEN, OWNER_CHANGES)},  # admins name the store
    "review_insights": {
        OWNER: (OWNER_REVIEWS,),
        ADMIN: (ADMIN_REVIEWS,),
    },
    "batching": {ADMIN: (ADMIN_DISPATCH,)},
    "rider_help": {RIDER: (RIDER_NOW, RIDER_PAY, RIDER_ACCOUNT)},
}


def for_assistant(assistant: str, role: Role) -> tuple[Group, ...]:
    return SUGGESTIONS.get(assistant, {}).get(role, ())
