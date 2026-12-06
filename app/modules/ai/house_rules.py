"""Rules every QuickServe agent follows, added to each agent's own instructions.

Found on the live site with Groq: after a handoff, the specialist often replied
"Let me check the status of your order for you. One moment…" and called no
tool. With the Agents SDK a reply without a tool call is the final answer, so
the person was left with a promise and nothing after it. The handoff now hides
the transfer from the specialist (orchestrator.py), and this rule says it in
words: there's no "later" in a turn.
"""

from agents import Agent

ANSWER_NOW = """
Answer within this reply. If a tool can answer, call it now, before you write anything. Never reply that you'll
check, look into it, or pass the person to someone: your reply ends your turn, and nothing happens after it.
"""


def _with_rules(own):
    """Instructions as the SDK wants them: a function of exactly (context, agent)."""

    def instructions(ctx, agent):
        text = own(ctx, agent) if callable(own) else (own or "")
        return text + ANSWER_NOW

    instructions._house_rules = True  # type: ignore[attr-defined]
    return instructions


def add_house_rules(*agents: Agent) -> None:
    """Append ANSWER_NOW to each agent's instructions, whether they're text or a function."""
    for agent in agents:
        if not getattr(agent.instructions, "_house_rules", False):  # shared agents get it once
            agent.instructions = _with_rules(agent.instructions)
