"""Offline demo mode (AI_OFFLINE_DEMO=true): the assistants without a language model.

When no AI key is set, this rule-based stand-in takes the model's place. It
reads the person's message, picks a handoff or a tool by keywords, and writes
the answer from the tool's result. Everything else is the real system: the
same agents, tools, permission checks, guardrails, confirmation cards and
logs. So a demo without a key (or without internet) still shows what the
assistants do and what they're not allowed to do. What it can't show is the
model's judgement: it only understands the phrasings below, and every answer
starts with "Offline demo" so nobody mistakes it for the real assistant.

The rules, in the order they're tried:
1. A tool ran this turn: chain one follow-up if the question asks for it
   (cancel the order just listed, batch the orders just checked), otherwise
   answer from the result.
2. An entry agent with no handoff yet: hand off by keywords (or answer a
   "show my orders" itself).
3. A specialist: call the tool whose keywords match, or its default read tool.

The real model is always used when AI_API_KEY is set; this is only a fallback.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from agents.items import ModelResponse
from agents.models.interface import Model
from agents.usage import Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

PREFIX = "Offline demo (no AI model): "
REASON = "Asked in the offline demo"
_ids = count(1)

# ---------- What the person asked ----------


@dataclass
class Turn:
    """The conversation as the model sees it, reduced to what the rules need."""

    question: str  # the latest message from the person, lower-cased
    calls: list[tuple[str, dict, Any]] = field(default_factory=list)  # this turn: (tool, arguments, result)
    system: str = ""

    def has(self, *words: str) -> bool:
        return any(w in self.question for w in words)

    @property
    def last(self) -> tuple[str, dict, Any] | None:
        return self.calls[-1] if self.calls else None

    @property
    def handed_off(self) -> bool:
        return any(name.startswith("transfer_to_") for name, _, _ in self.calls)


def read_turn(items: list, system: str) -> Turn:
    """The latest user message, and the tool calls and results since it."""
    question, start = "", 0
    for i, item in enumerate(items):
        if isinstance(item, dict) and item.get("role") == "user":
            content = item.get("content")
            question = content if isinstance(content, str) else " ".join(_texts(content))
            start = i + 1
    names: dict[str, tuple[str, dict]] = {}
    turn = Turn(question=question.lower(), system=system)
    for item in items[start:]:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            names[item.get("call_id")] = (item.get("name", ""), args)
        elif item.get("type") == "function_call_output" and item.get("call_id") in names:
            name, args = names[item["call_id"]]
            turn.calls.append((name, args, _parse(item.get("output"))))
    return turn


def _texts(content) -> list[str]:
    if not isinstance(content, list):
        return [str(content or "")]
    return [c.get("text", "") for c in content if isinstance(c, dict)]


def _parse(output):
    text = output if isinstance(output, str) else " ".join(_texts(output))
    try:
        return json.loads(text)
    except ValueError:
        return text  # a declined confirmation comes back as plain text


# ---------- Handoffs (entry agents) ----------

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


def pick_handoff(turn: Turn, handoffs: set[str]) -> str | None:
    for agent, words in HANDOFF_WORDS:
        if f"transfer_to_{agent}" in handoffs and turn.has(*words):
            return f"transfer_to_{agent}"
    return None


# ---------- Tools (specialists) ----------

_RIDER = re.compile(r"\bqsr-\d+\b", re.IGNORECASE)
_PEOPLE = re.compile(r"\bfor (\d|two|three|four|five|six)\b")
_BUDGET = re.compile(r"(?:₹|rs\.?\s*|under\s+)(\d{2,5})")
_STORE_HINT = re.compile(r"opened for store ([0-9a-f-]{36})")
_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
TOPICS = [
    ("TEMPERATURE", ("cold", "temperature", "warm")),
    ("LATE", ("late", "slow delivery", "delay")),
    ("PORTION", ("portion", "small", "quantity")),
    ("PACKAGING", ("packaging", "spill", "leak")),
    ("WRONG_ITEM", ("wrong", "missing")),
    ("TASTE", ("taste", "bland", "salty", "spicy")),
    ("VALUE", ("price", "value", "expensive", "costly")),
    ("HYGIENE", ("hygiene", "hair", "dirty")),
]
_FILLER = {
    "find",
    "me",
    "near",
    "some",
    "something",
    "for",
    "a",
    "an",
    "the",
    "i",
    "want",
    "please",
    "show",
    "any",
    "good",
    "?",
}


def _store(turn: Turn) -> str | None:
    """The store the chat was opened for (the partner app's selection), if any."""
    m = _STORE_HINT.search(turn.system)
    return m.group(1) if m else None


_ORDER = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def _order(turn: Turn) -> str | None:
    m = _ORDER.search(turn.question)
    return m.group() if m else None


def _rider(turn: Turn) -> str | None:
    m = _RIDER.search(turn.question)
    return m.group().upper() if m else None


def _topic(turn: Turn) -> str | None:
    return next((topic for topic, words in TOPICS if turn.has(*words)), None)


_WITHIN = re.compile(r"(\d{2,3})\s*(?:min|minute)")


def _minutes(turn: Turn) -> int | None:
    m = _WITHIN.search(turn.question)
    return min(max(int(m.group(1)), 10), 120) if m else None


def _period(turn: Turn) -> str:
    return "month" if turn.has("month") else "week" if turn.has("week") else "today"


def _veg(turn: Turn) -> bool:
    return turn.has("veg") and not turn.has("non-veg", "non veg")


def _combos(turn: Turn) -> dict:
    people = _PEOPLE.search(turn.question)
    budget = _BUDGET.search(turn.question)
    n = people.group(1) if people else "2"
    return {
        "people": int(_WORDS.get(n, n)),
        "budget_rupees": int(budget.group(1)) if budget else 500,
        "veg_only": _veg(turn),
        "craving": None,
        "restaurant_id": None,
    }


def _search(turn: Turn) -> dict | None:
    words = [w.strip("?.,!") for w in turn.question.split()]
    query = " ".join(w for w in words if w and w not in _FILLER and w != "veg")[:60]
    return {"query": query, "veg_only": _veg(turn)} if len(query) >= 2 else None


def _open(turn: Turn, open_: bool) -> dict | None:
    store = _store(turn)
    return {"store": store, "open": open_} if store else None  # without a selected store: my_stores first


Args = Callable[[Turn], dict | None]
# (words that must appear (any), tool, arguments). The first rule whose tool the
# agent has and whose arguments can be filled wins. An empty word list always matches.
TOOL_RULES: list[tuple[tuple[str, ...], str, Args]] = [
    # Rider help (a rider asking about themselves).
    (("why", "not getting"), "why_no_offers", lambda t: {}),
    (("earn", "pay", "money"), "my_earnings", lambda t: {"period": _period(t)}),
    (("deliveries", "last few"), "my_deliveries", lambda t: {"limit": 5}),
    (("next", "offer", "trip", "pick up", "deliver"), "current_trip", lambda t: {}),
    (("rating", "online", "account", "status"), "my_status", lambda t: {}),
    # Rider operations: actions name a rider code, and always end in a confirmation card.
    (("suspend",), "request_rider_suspension", lambda t: _rider(t) and {"rider": _rider(t), "reason": REASON}),
    (
        ("reassign", "someone else", "take back", "take the trip"),
        "request_trip_reassignment",
        lambda t: _rider(t) and {"rider": _rider(t), "reason": REASON},
    ),
    (("qsr-",), "rider_details", lambda t: _rider(t) and {"rider": _rider(t)}),
    (
        ("online", "on delivery", "on a delivery", "free", "on shift"),
        "list_active_riders",
        lambda t: {"only_on_delivery": t.has("deliver")},
    ),
    (("alert",), "rider_alerts", lambda t: {"rider": _rider(t), "kind": None}),
    ((), "rider_exceptions", lambda t: {}),
    # Batching: dispatch is an action; everything else starts from the preview.
    (("dispatch",), "dispatch_now", lambda t: {"reason": REASON}),
    ((), "batching_preview", lambda t: {}),
    # Reviews: admins compare stores on one topic, or look at rider reviews.
    (("rider",), "rider_review_summary", lambda t: {"days": 30}),
    (
        ("which stores", "compare", "most complaints", "worst"),
        "stores_with_complaint",
        lambda t: _topic(t) and {"topic": _topic(t), "days": 30},
    ),
    # The store: actions first (they end in a confirmation card), then reads.
    (("pause", "stop taking", "close"), "set_store_open", lambda t: _open(t, False)),
    (("reopen", "resume", "start taking"), "set_store_open", lambda t: _open(t, True)),
    (("pause", "stop taking", "close", "reopen", "resume", "start taking"), "my_stores", lambda t: {"query": None}),
    (("kitchen", "prep", "fast", "slow"), "prep_times", lambda t: {"store": _store(t), "days": 7}),
    (("sell", "sold out"), "sold_out_items", lambda t: {"store": _store(t), "days": 7}),
    (("right now", "live", "orders now"), "orders_now", lambda t: {"store": _store(t)}),
    (("switched off", "which dishes", "menu"), "menu_items", lambda t: {"store": _store(t), "query": None}),
    (("review", "complain", "say"), "review_summary", lambda t: {"store": _store(t), "days": 30}),
    ((), "store_performance", lambda t: {"store": _store(t), "days": 7}),
    ((), "review_summary", lambda t: {"store": _store(t), "days": 30}),
    # Food: "under 30 minutes" is about speed (before the budget rule, which also reads "under").
    (
        ("minute", "mins", "quick", "fast"),
        "restaurants_near_me",
        lambda t: {"within_minutes": _minutes(t), "cuisine": None},
    ),
    (("offer", "coupon", "discount"), "list_offers", lambda t: {"restaurant_id": None}),
    # Food: a group and a budget means combos; anything else is a search.
    (("for two", "for 2", "for three", "for four", "budget", "under", "₹", "combo"), "find_combos", _combos),
    ((), "search_food", _search),
    # Orders: an admin names the order by its id; a customer means their latest.
    ((), "diagnose_order", lambda t: _order(t) and {"order_id": _order(t)}),
    ((), "list_my_recent_orders", lambda t: {"limit": 1}),
]

# What an entry agent answers itself, without handing off.
DIRECT: list[tuple[tuple[str, ...], str, dict]] = [
    (("show my orders", "my orders", "recent orders", "what did i order"), "list_my_recent_orders", {"limit": 5}),
    (("which stores", "my stores", "stores do i"), "my_stores", {"query": None}),
]


def pick_tool(turn: Turn, tools: set[str]) -> tuple[str, dict] | None:
    for words, tool, args in TOOL_RULES:
        if tool in tools and (not words or turn.has(*words)):
            filled = args(turn)
            if filled is not None and filled is not False:
                return tool, filled
    return None


def follow_up(turn: Turn, tools: set[str]) -> tuple[str, dict] | None:
    """One more tool call that uses the result just received."""
    name, _, result = turn.last
    data = result.get("data") if isinstance(result, dict) else None
    if name == "list_my_recent_orders" and isinstance(data, list) and data:
        order = data[0]["order_id"]
        if turn.has("cancel") and "request_cancellation" in tools:
            return "request_cancellation", {"order_id": order, "reason": REASON}
        if turn.has("refund") and "request_refund" in tools:
            return "request_refund", {"order_id": order, "reason": REASON}
        if "diagnose_order" in tools:
            return "diagnose_order", {"order_id": order}
    if name == "batching_preview" and isinstance(data, dict) and data.get("would_form"):
        if turn.has("together", "batch them", "make a batch", "group") and "check_batch" in tools:
            return "check_batch", {"orders": data["would_form"][0]["refs"]}
    if name == "check_batch" and isinstance(data, dict) and data.get("possible"):
        if turn.has("batch them", "make a batch", "create", "go ahead") and "create_batch" in tools:
            return "create_batch", {"orders": data["best_stop_order"], "reason": REASON}
    stores = data.get("stores") if name == "my_stores" and isinstance(data, dict) else None
    if stores and "set_store_open" in tools:  # the owner's first store
        if turn.has("pause", "stop taking", "close"):
            return "set_store_open", {"store": stores[0]["store_id"], "open": False}
        if turn.has("reopen", "resume", "start taking"):
            return "set_store_open", {"store": stores[0]["store_id"], "open": True}
    return None


# ---------- Writing the answer ----------

HEADINGS = {
    "rider_exceptions": "What needs attention",
    "batching_preview": "What's waiting to go out",
    "check_batch": "Can these orders go together?",
    "diagnose_order": "Where your order is",
    "list_my_recent_orders": "Your recent orders",
    "prep_times": "Kitchen times",
    "sold_out_items": "What sold out",
    "store_performance": "How the store is doing",
    "orders_now": "Orders right now",
    "review_summary": "What the reviews say",
    "stores_with_complaint": "Stores with this complaint",
    "rider_review_summary": "Rider reviews",
    "find_combos": "Combos that fit",
    "search_food": "What I found",
    "restaurants_near_me": "Restaurants by delivery time",
    "list_active_riders": "Riders",
    "my_stores": "Your stores",
    "my_earnings": "Your pay",
    "my_deliveries": "Your recent deliveries",
    "current_trip": "Your trip",
    "my_status": "Your account",
    "why_no_offers": "Why offers may not be coming",
    "menu_items": "Your menu",
    "rider_alerts": "Open rider alerts",
    "list_offers": "Offers you can use",
}
_HIDDEN = re.compile(r"(^id$|_id$|_ids$|^ids$|_at$|lat$|lng$|latitude|longitude|^is_demo_fleet$)")


def _key(k: str) -> str:
    return k.replace("_", " ").capitalize()


def _scalar(v) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    return str(v)


def _flat(d: dict) -> str:
    """One line for a small record: "Name: Sindhi Sweets, waiting minutes: 26"."""
    parts = [
        f"{_key(k)}: {_scalar(v)}"
        for k, v in d.items()
        if not _HIDDEN.search(k) and v not in (None, "", [], {}) and not isinstance(v, dict | list)
    ]
    return ", ".join(parts)


def render(value, depth: int = 0, limit: int = 5) -> list[str]:
    """Tool data as short lines a person can read. Numbers are copied exactly."""
    pad = "  " * depth
    if isinstance(value, list):
        if not value:
            return [f"{pad}• none"]
        lines = []
        for item in value[:limit]:
            if isinstance(item, dict):
                lines.append(f"{pad}• {_flat(item)}")
            else:
                lines.append(f"{pad}• {_scalar(item)}")
        if len(value) > limit:
            lines.append(f"{pad}• …and {len(value) - limit} more")
        return lines
    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if _HIDDEN.search(k) or v in (None, "", {}):
                continue
            if isinstance(v, list | dict) and depth < 2:
                count_ = f" ({len(v)})" if isinstance(v, list) else ""
                lines.append(f"{pad}{_key(k)}{count_}:")
                lines += render(v, depth + 1, 3)
            elif not isinstance(v, list | dict):
                lines.append(f"{pad}{_key(k)}: {_scalar(v)}")
        return lines
    return [f"{pad}{_scalar(value)}"]


def answer(turn: Turn) -> str:
    name, _, result = turn.last
    if isinstance(result, str):  # the person said no to a confirmation
        return PREFIX + "OK, nothing was changed."
    if isinstance(result, dict) and "error" in result:
        return PREFIX + f"I couldn't do that: {result.get('message', 'something went wrong')}"
    data = result.get("data") if isinstance(result, dict) else result
    if name == "list_my_recent_orders" and data == []:
        return PREFIX + "You haven't ordered anything yet."
    heading = HEADINGS.get(name, _key(name))
    return PREFIX + heading + "\n" + "\n".join(render(data))


def help_text(handoffs: set[str], tools: set[str]) -> str:
    topics = {
        "order_support": "an order (where it is, cancelling it)",
        "customer_ordering": 'finding food ("something for two on a budget")',
        "store_manager": "the kitchen, sales, what sells out, pausing orders",
        "review_insights": "what reviews complain about",
        "rider_ops": "riders and deliveries that need attention",
        "batching": "orders waiting to go out",
    }
    names = [text for agent, text in topics.items() if f"transfer_to_{agent}" in handoffs]
    if names:
        return PREFIX + "I only understand simple questions. Ask about " + "; ".join(names) + "."
    return PREFIX + "I only understand a few phrasings here. Try one of the suggested questions."


# ---------- The model ----------


def _call(tool: str, arguments: dict) -> ResponseFunctionToolCall:
    n = next(_ids)
    return ResponseFunctionToolCall(
        id=f"fc_offline_{n}",
        call_id=f"call_offline_{n}",
        name=tool,
        arguments=json.dumps(arguments),
        type="function_call",
        status="completed",
    )


def _say(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id=f"msg_offline_{next(_ids)}",
        content=[ResponseOutputText(text=text, type="output_text", annotations=[])],
        role="assistant",
        status="completed",
        type="message",
    )


def decide(turn: Turn, tools: set[str], handoffs: set[str]):
    """The next step: a tool call, a handoff, or the answer."""
    if turn.last and not turn.last[0].startswith("transfer_to_"):
        step = follow_up(turn, tools)
        return _call(*step) if step else _say(answer(turn))
    if handoffs and not turn.handed_off:  # an entry agent
        for words, tool, args in DIRECT:
            if tool in tools and turn.has(*words):
                return _call(tool, args)
        target = pick_handoff(turn, handoffs)
        return _call(target, {}) if target else _say(help_text(handoffs, tools))
    step = pick_tool(turn, tools)
    return _call(*step) if step else _say(help_text(handoffs, tools))


class OfflineModel(Model):
    """Takes the LLM's place in a run when AI_OFFLINE_DEMO=true and no key is set."""

    model = "offline-demo"

    async def get_response(
        self, system_instructions, input, model_settings, tools, output_schema, handoffs, tracing, **_
    ):
        items = [{"role": "user", "content": input}] if isinstance(input, str) else list(input)
        turn = read_turn(items, system_instructions or "")
        step = decide(turn, {t.name for t in tools}, {h.tool_name for h in handoffs})
        return ModelResponse(output=[step], usage=Usage(requests=1), response_id=None)

    def stream_response(self, *args, **kwargs):  # QuickServe doesn't stream
        raise NotImplementedError
