"""Where the time goes: one log line per request, e.g.

    POST /api/jobs/3/checks 201 14210ms db=9q/310ms | save=4 prepare=180 ai=13600 parse=6 db_save=290

  - total time, how many database queries the request made and how long they took,
  - and for steps marked with `with step("name"):` (e.g. inside create_check), each step's time.

The same numbers go into the Server-Timing response header (browser dev tools, Network tab).
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event
from starlette.datastructures import MutableHeaders

log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal

# The numbers of the request being handled. A dict, so threads the request runs work in
# (sync endpoints, run_in_threadpool) add to the same one: they get a copy of the context,
# which still points at this dict.
_current: ContextVar[dict | None] = ContextVar("request_timing", default=None)


def install_query_counter(engine) -> None:
    """Counts every SQL statement (and its time) against the request that ran it."""

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        conn.info.setdefault("timing_started", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):
        started = conn.info["timing_started"].pop()
        stats = _current.get()
        if stats is not None:
            stats["queries"] += 1
            stats["db_ms"] += (time.perf_counter() - started) * 1000


@contextmanager
def step(name: str):
    """Times one step of a request: `with step("ai"): ...`. Does nothing outside a request."""
    started = time.perf_counter()
    try:
        yield
    finally:
        stats = _current.get()
        if stats is not None:
            stats["steps"][name] = stats["steps"].get(name, 0) + (time.perf_counter() - started) * 1000


class TimingMiddleware:
    """Plain ASGI middleware (not BaseHTTPMiddleware), so file downloads still stream."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        stats = {"queries": 0, "db_ms": 0.0, "steps": {}}
        token = _current.set(stats)
        started = time.perf_counter()
        status = 500

        async def send_with_timing(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                ms = (time.perf_counter() - started) * 1000
                MutableHeaders(scope=message).append(
                    "Server-Timing", f"app;dur={ms:.0f}, db;dur={stats['db_ms']:.0f};desc=\"{stats['queries']} queries\"")
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            _current.reset(token)
            ms = (time.perf_counter() - started) * 1000
            steps = " ".join(f"{k}={v:.0f}" for k, v in stats["steps"].items())
            log.info("%s %s %s %.0fms db=%dq/%.0fms%s", scope["method"], scope["path"], status, ms,
                     stats["queries"], stats["db_ms"], f" | {steps}" if steps else "")
