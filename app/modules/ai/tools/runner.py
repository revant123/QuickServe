"""How every AI tool runs: the same checks, limits and records for all of them.

A tool body is an ordinary function `(db, user) -> result` that calls existing
service functions. `run_tool` wraps it:

1. Role check against the server-side context (and the user's role right now,
   in case it changed during the conversation).
2. A fresh database session in a worker thread. The app's SQLAlchemy sessions
   are synchronous and the agent runner is async; a session is never shared
   between threads.
3. A timeout (AI_TOOL_TIMEOUT_SECONDS).
4. Errors become short, safe messages for the model ("No such order for this
   account"), never stack traces, SQL or other people's data. The existing
   services already answer 404 for someone else's order, so a tool can't even
   confirm that it exists.
5. A record (ai_tool_calls), a metric, and an entry for the dashboard.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from agents import RunContextWrapper
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.exceptions import DomainError, Forbidden, NotFound, Unauthorized
from app.core.logging import log_event
from app.core.metrics import AI_TOOL_CALLS
from app.database.session import SessionLocal
from app.modules.ai.context import AIContext, ToolAction
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.ai")


class ToolArgumentError(Exception):
    """The model passed something unusable (not an order id, out of range)."""


def parse_uuid(value: str, what: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, AttributeError):
        raise ToolArgumentError(f"'{value}' is not a valid {what}. Look it up first instead of guessing.") from None


def _jsonable(result: Any) -> Any:
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    if isinstance(result, list):
        return [_jsonable(r) for r in result]
    return result


def _in_session(user_id: uuid.UUID, role: Role, work: Callable[[Any, User], Any]) -> Any:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or user.role is not role:
            raise Forbidden("Your account changed; start a new conversation")
        return _jsonable(work(db, user))


async def run_tool(
    wrapper: RunContextWrapper[AIContext],
    tool: str,
    label: str,
    roles: set[Role],
    work: Callable[[Any, User], Any],
    log_args: dict | None = None,
) -> str:
    """Run one tool body; always returns JSON text for the model (data or an error)."""
    ctx = wrapper.context
    started = time.monotonic()
    status, error, payload = "ok", None, None
    if ctx.role not in roles:
        status, payload = (
            "not_allowed",
            {"error": "not_allowed", "message": "This tool isn't available for your account."},
        )
    else:
        try:
            data = await asyncio.wait_for(
                asyncio.to_thread(_in_session, ctx.user_id, ctx.role, work),
                timeout=get_settings().ai_tool_timeout_seconds,
            )
            payload = {"data": data}
        except ToolArgumentError as exc:
            status, payload = "invalid_arguments", {"error": "invalid_arguments", "message": str(exc)}
        except NotFound:
            status, payload = (
                "not_found",
                {"error": "not_found", "message": "Nothing found for this account with that id."},
            )
        except (Forbidden, Unauthorized) as exc:
            status, payload = "not_allowed", {"error": "not_allowed", "message": str(exc) or "Not allowed."}
        except DomainError as exc:  # a business rule said no: the model should explain it
            status, payload = "rejected", {"error": "rejected", "message": str(exc)}
        except TimeoutError:
            status, payload = "timeout", {"error": "timeout", "message": "That took too long. Try again in a moment."}
        except Exception as exc:  # a bug: log it in full, tell the model nothing about internals
            status, error = "error", f"{type(exc).__name__}: {exc}"[:200]
            log.exception("ai tool failed", extra={"tool": tool})
            payload = {"error": "error", "message": "Something went wrong looking that up."}

    text = json.dumps(payload, default=str, ensure_ascii=False)
    duration = int((time.monotonic() - started) * 1000)
    if status == "ok":
        ctx.facts.append(text)
    ctx.actions.append(ToolAction(tool=tool, label=label, status=status))
    ctx.tool_calls.append(
        {
            "tool": tool,
            "status": status,
            "arguments": log_args or {},
            "duration_ms": duration,
            "error": (error or (payload.get("message") if status != "ok" else None) or "")[:200] or None,
        }
    )
    AI_TOOL_CALLS.labels(tool, status).inc()
    log_event(log, logging.INFO, "ai tool call", tool=tool, status=status, duration_ms=duration)
    return text
