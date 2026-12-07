"""Which specialist a message is about, by keywords.

Used twice: the offline demo routes with it (no model), and the general
assistant uses it as a backstop when the real model *says* it's passing the
person on but doesn't call the handoff (found on the live site: "Transferring
to customer ordering…" and nothing after it). The model still routes first;
this only catches the miss, and only among the specialists the person's role
can reach.
"""

# Most specific first: "which orders can go together?" is batching, not order help.
HANDOFF_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("review_insights", ("review", "complain", "complaint", "rating", "feedback", "customers say")),
    ("batching", ("waiting to go", "go out", "batch", "together", "dispatch", "share a rider")),
    (
        "store_manager",
        (
            "kitchen",
            "prep",
            "fast",
            "slow",
            "sell",
            "sold out",
            "sales",
            "menu",
            "pause",
            "reopen",
            "start taking",
            "capacity",
            "orders right now",
            "my store",
            "switched off",
            "dishes",
        ),
    ),
    (
        "rider_ops",
        (
            "rider",
            "attention",
            "alert",
            "silent",
            "suspend",
            "reassign",
            "trip",
            "on delivery",
            "on a delivery",
            "online",
        ),
    ),
    # "my order", not "order": "food that can be ordered in 30 minutes" is the food assistant's.
    ("order_support", ("my order", "my latest order", "the order", "late", "where is", "cancel", "refund")),
    (
        "customer_ordering",
        (
            "eat",
            "food",
            "hungry",
            "recommend",
            "suggest",
            "budget",
            "under",
            "veg",
            "combo",
            "dish",
            "minute",
            "near me",
            "offer",
            "coupon",
            "discount",
        ),
    ),
]

# The specialists' own names, as a model writes them when it promises a handoff.
NAMES: dict[str, tuple[str, ...]] = {
    "order_support": ("order support", "order help"),
    "customer_ordering": ("customer ordering", "food assistant", "ordering specialist", "ordering"),
    "store_manager": ("store assistant", "store manager"),
    "review_insights": ("review insights", "reviews specialist"),
    "rider_ops": ("rider operations", "rider ops"),
    "batching": ("batching",),
}


def pick(text: str, allowed: set[str]) -> str | None:
    """The first specialist (most specific first) whose words appear in the text."""
    low = text.lower()
    for agent, words in HANDOFF_WORDS:
        if agent in allowed and any(w in low for w in words):
            return agent
    return None


def named(text: str, allowed: set[str]) -> str | None:
    """The specialist a reply names ("Transferring you to order support")."""
    low = text.lower()
    for agent, names in NAMES.items():
        if agent in allowed and any(n in low for n in names):
            return agent
    return None
