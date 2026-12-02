"""Guardrails: deterministic checks around every run.

They add to, never replace, the permission checks inside each tool.

- Input: refuse card numbers before anything reaches the model. The check runs
  first and blocks (run_in_parallel=False), so a blocked message costs no tokens.
- Output: every rupee amount in the answer must appear in a tool result from
  this run. A model that "rounds" a ₹318.50 bill to ₹300, or invents a
  discount, is stopped and the person gets a safe reply instead.
"""

import re

from agents import Agent, GuardrailFunctionOutput, RunContextWrapper, input_guardrail, output_guardrail

from app.modules.ai.context import AIContext

# 13-19 digits, optionally in groups: the shape of a payment card number.
_CARDISH = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
# ₹318.50, Rs. 318, INR 1,250, 318 rupees
_MONEY = re.compile(
    r"(?:₹|\bRs\.?|\bINR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|\b([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:rupees|rs\b)",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def has_card_number(text: str) -> bool:
    for m in _CARDISH.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


def _amount(raw: str) -> float | None:
    try:
        return round(float(raw.replace(",", "")), 2)
    except ValueError:
        return None


def ungrounded_amounts(answer: str, facts: list[str]) -> list[str]:
    """Rupee amounts in the answer that no tool result contains."""
    known = {a for fact in facts for n in _NUMBER.findall(fact) if (a := _amount(n)) is not None}
    missing = []
    for m in _MONEY.finditer(answer):
        raw = m.group(1) or m.group(2)
        value = _amount(raw)
        if value is not None and value not in known:
            missing.append(raw)
    return missing


@input_guardrail(run_in_parallel=False)
async def no_card_numbers(ctx: RunContextWrapper[AIContext], agent: Agent, user_input) -> GuardrailFunctionOutput:
    text = user_input if isinstance(user_input, str) else " ".join(str(i.get("content", "")) for i in user_input)
    found = has_card_number(text)
    return GuardrailFunctionOutput(output_info={"card_number": found}, tripwire_triggered=found)


@output_guardrail
async def amounts_come_from_tools(ctx: RunContextWrapper[AIContext], agent: Agent, output) -> GuardrailFunctionOutput:
    missing = ungrounded_amounts(str(output), ctx.context.facts)
    return GuardrailFunctionOutput(output_info={"ungrounded": missing}, tripwire_triggered=bool(missing))


CARD_REPLY = (
    "Please don't share card numbers here. QuickServe never needs them in chat, "
    "and I've ignored that message. How else can I help with your order?"
)
UNVERIFIED_REPLY = (
    "Sorry, I couldn't put together an answer I could verify against your order details. "
    "Please try asking again, or check the order page for the exact amounts."
)
