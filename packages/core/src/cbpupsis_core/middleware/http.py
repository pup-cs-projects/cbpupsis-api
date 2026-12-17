"""Middleware registration.

Two cross-cutting concerns that genuinely belong here, because neither depends
on which endpoint was matched:

- **Correlation id** — threads a request id through logs and back to the client
  in ``X-Request-ID``. Convenience now; essential for tracing after a split.
- **CORS** — browser-enforced origin policy, applied before routing.

Authorization deliberately does NOT live here. Middleware runs before routing
resolves, so it would have to re-derive "which permission does this path need?"
from a URL pattern table — a second source of truth that silently fails open
when someone adds an endpoint and forgets the entry. Permission checks belong in
endpoint dependencies (``cbpupsis_shared.domains.iam.dependencies``), where the
requirement sits beside the handler it guards.
"""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from cbpupsis_core.config import settings
from cbpupsis_core.logging import request_id_var, request_log_path
from cbpupsis_core.metrics import (
    REQUEST_5XX_METRIC,
    REQUEST_COUNT_METRIC,
    REQUEST_LATENCY_METRIC,
    embedded_metrics,
)

logger = logging.getLogger(__name__)


def register_middleware(app: FastAPI) -> None:
    """Attach application middleware to ``app``."""

    # Added first so it runs outermost: every response, including those from
    # error handlers, carries a correlation id.
    @app.middleware("http")
    async def add_correlation_id(request: Request, call_next):
        """Assign or propagate a request id, and log the request's outcome."""
        # Accept an inbound id so a trace spans services once a domain is
        # extracted; generate one otherwise.
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        # The ContextVar reaches loggers in services and event handlers that
        # never see `request`; request.state serves code that has the request.
        request_id_var.set(request_id)
        request.state.request_id = request_id

        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000

        response.headers["X-Request-ID"] = request_id
        private = getattr(request.state, "private_response", False)
        if private:
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        path = request_log_path(request)
        if private and response.status_code >= 400:
            logger.warning(
                "grades.request_refused",
                extra={"path": path, "status_code": response.status_code},
            )
        # Structured: a stable message plus queryable fields, rather than one
        # formatted string a log aggregator would have to parse.
        # The line doubles as CloudWatch metrics (embedded metric format):
        # request count, 5xx count, and latency are what the Superadmin health
        # page and its alarms read (US-ADM-003). ``code`` is the error's stable
        # code when an AppError produced the response.
        logger.info(
            "request.completed",
            extra={
                "method": request.method,
                "path": path,
                "status_code": response.status_code,
                "code": getattr(request.state, "error_code", None),
                "duration_ms": round(elapsed_ms, 1),
                **embedded_metrics(
                    {
                        REQUEST_COUNT_METRIC: (1, "Count"),
                        REQUEST_5XX_METRIC: (
                            1 if response.status_code >= 500 else 0,
                            "Count",
                        ),
                        REQUEST_LATENCY_METRIC: (round(elapsed_ms, 1), "Milliseconds"),
                    }
                ),
            },
        )
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Lets browser clients read the correlation id off the response, so a
        # frontend bug report can cite the same id that appears in the logs,
        # and the wait a 429 or 423 asks for, which is not a CORS-safelisted
        # header and is otherwise hidden from cross-origin scripts.
        expose_headers=["X-Request-ID", "Retry-After"],
    )
