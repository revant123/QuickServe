"""A scripted stand-in for the LLM, so AI tests are deterministic and free.

The script is what the "model" does on each turn, in order:

    ScriptedModel([
        call("list_my_recent_orders", limit=1),       # turn 1: call a tool
        lambda seen: call("diagnose_order", order_id=seen.last_output()["data"][0]["order_id"]),
        say("Your order is being prepared."),          # turn 3: final answer
    ])

A step can be a function of what the model has seen so far (`Seen`), to use a
previous tool's output; or an exception instance, to simulate the provider
failing. Everything the agent sent is kept in `.requests` for assertions.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count

from agents.items import ModelResponse
from agents.models.interface import Model
from agents.usage import Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

_ids = count(1)


def call(tool: str, **arguments) -> ResponseFunctionToolCall:
    n = next(_ids)
    return ResponseFunctionToolCall(
        id=f"fc_{n}",
        call_id=f"call_{n}",
        name=tool,
        arguments=json.dumps(arguments),
        type="function_call",
        status="completed",
    )


def say(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id=f"msg_{next(_ids)}",
        content=[ResponseOutputText(text=text, type="output_text", annotations=[])],
        role="assistant",
        status="completed",
        type="message",
    )


@dataclass
class Seen:
    system: str | None
    items: list

    def outputs(self) -> list[dict]:
        """Every tool output the model has received, parsed."""
        return [
            json.loads(i["output"])
            for i in self.items
            if isinstance(i, dict) and i.get("type") == "function_call_output"
        ]

    def last_output(self) -> dict:
        return self.outputs()[-1]

    def user_texts(self) -> list[str]:
        return [
            i["content"]
            for i in self.items
            if isinstance(i, dict) and i.get("role") == "user" and isinstance(i.get("content"), str)
        ]


class ScriptedModel(Model):
    def __init__(self, steps: list):
        self.steps = list(steps)
        self.requests: list[Seen] = []
        self.model = "scripted-test-model"

    async def get_response(
        self, system_instructions, input, model_settings, tools, output_schema, handoffs, tracing, **_
    ):
        items = [input] if isinstance(input, str) else list(input)
        seen = Seen(system_instructions, [i if isinstance(i, dict) else {"role": "user", "content": i} for i in items])
        seen.tool_names = [t.name for t in tools]
        seen.handoff_names = [h.tool_name for h in handoffs]
        self.requests.append(seen)
        if not self.steps:
            raise AssertionError("The scripted model ran out of steps")
        step = self.steps.pop(0)
        if isinstance(step, Callable) and not isinstance(step, BaseException):
            step = step(seen)
        if isinstance(step, BaseException):
            raise step
        return ModelResponse(
            output=[step],
            usage=Usage(requests=1, input_tokens=100, output_tokens=20, total_tokens=120),
            response_id=None,
        )

    def stream_response(self, *args, **kwargs):  # not used: QuickServe doesn't stream yet
        raise NotImplementedError
