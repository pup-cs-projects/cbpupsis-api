"""Errors the monitoring domain raises."""

from __future__ import annotations

from cbpupsis_core.exceptions import AppError


class MonitoringError(AppError):
    """Base for every error raised by the monitoring domain."""


class MonitoringUnavailableError(MonitoringError):
    """CloudWatch could not be read, or is not configured (HTTP 503).

    Raised instead of answering with empty or zero numbers: a health page that
    shows 0 percent errors because it could not read the metrics is worse than
    one that says it cannot tell.
    """

    status_code = 503
    code = "SERVICE_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__(
            "System health data is temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "30", "Cache-Control": "private, no-store"},
        )


class InvalidMonitoringQueryError(MonitoringError):
    """A filter of the error log is invalid (HTTP 400)."""

    status_code = 400
    code = "INVALID_INPUT"

    def __init__(self, detail: str, field: str) -> None:
        super().__init__(detail, response_fields={"field": field})
