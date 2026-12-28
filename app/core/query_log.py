"""SQL query log: one line per statement, with its time, row count and the request that ran it.

    [query] 1.2 ms | 27 rows | GET /api/v1/restaurants | SELECT restaurants.id, ...

Turned on with QUERY_LOG (see app/core/config.py). Values are NEVER logged, only
placeholders like %(email_1)s: they include emails, addresses and password hashes.
For the same reason a failure logs PostgreSQL's error code, not its message, which
can quote a value. (SQL_ECHO prints the values too, so it's for your laptop only.)
"""

import logging
import time
from contextvars import ContextVar
from typing import Literal

from sqlalchemy import event
from sqlalchemy.engine import Engine

log = logging.getLogger("quickserve.sql")

SLOW_MS = 200
MAX_SQL_LENGTH = 1000  # the ORM names every column, so a SELECT's WHERE comes late

# "GET /api/v1/orders" while a request is being handled, None in the worker and notifier.
current_request: ContextVar[str | None] = ContextVar("current_request", default=None)


def install_query_log(engine: Engine, mode: Literal["all", "slow"]) -> None:
    """'all' logs every statement a request runs, and background work only if it's slow
    or failed (the worker and notifier poll all day). 'slow' logs only slow or failed ones."""

    def write(started: float, outcome: str, statement: str, *, failed: bool = False) -> None:
        ms = (time.perf_counter() - started) * 1000
        request = current_request.get()
        if not failed and ms < SLOW_MS and (mode == "slow" or request is None):
            return
        sql = " ".join(statement.split())[:MAX_SQL_LENGTH]
        log.info("[query] %.1f ms | %s | %s | %s", ms, outcome, request or "background", sql)

    @event.listens_for(engine, "before_cursor_execute")
    def _start(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        # On the statement, not the connection: two threads can overlap on one connection.
        context.query_started = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _end(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        write(context.query_started, f"{max(cursor.rowcount, 0)} rows", statement)

    @event.listens_for(engine, "handle_error")
    def _failed(ctx):
        # Also called for errors outside a statement (e.g. can't connect): nothing to time.
        started = getattr(ctx.execution_context, "query_started", None)
        if started is not None:
            code = getattr(ctx.original_exception, "sqlstate", None) or type(ctx.original_exception).__name__
            write(started, f"FAILED {code}", ctx.statement or "", failed=True)
