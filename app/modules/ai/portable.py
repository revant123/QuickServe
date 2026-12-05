"""Tool schemas that every OpenAI-compatible provider accepts.

A tool with no arguments (rider_exceptions, batching_preview, and every
handoff) gets the schema {"type": "object", "properties": {}, "required": []}
from the SDK. OpenAI accepts it; Groq rejects the whole request:

    invalid JSON schema for tool transfer_to_order_support:
    'required' present but 'properties' is missing

(found on the live site). An empty "required" list says nothing, so leaving it
out changes no tool's meaning, and the schema stays valid JSON Schema and
valid for OpenAI's strict mode.
"""

from agents import Agent, FunctionTool, Handoff


def portable(schema: dict) -> dict:
    if not schema.get("properties") and schema.get("required") == []:
        return {k: v for k, v in schema.items() if k != "required"}
    return schema


def make_portable(*agents: Agent) -> None:
    """Fix every tool and handoff schema of these agents, in place (once, at import)."""
    for agent in agents:
        for tool in agent.tools:
            if isinstance(tool, FunctionTool):
                tool.params_json_schema = portable(tool.params_json_schema)
        for h in agent.handoffs:
            if isinstance(h, Handoff):
                h.input_json_schema = portable(h.input_json_schema)
