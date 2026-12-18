"""Response contracts of the Superadmin monitoring endpoints (US-ADM-003).

Serialized in camelCase, the names the task issue fixes: ``uptime24h``,
``p90Ms``, ``errorRate5xx``, ``requestId``, ``startedAt``.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

_CAMEL = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class HealthSummaryRead(BaseModel):
    """AC-ADM-003.1. Ratios are 0 to 1; a percentile is null only with no traffic."""

    model_config = _CAMEL

    # Explicit aliases: to_camel would write ``uptime24H``.
    uptime_24h: float = Field(ge=0, le=1, alias="uptime24h")
    uptime_30d: float = Field(ge=0, le=1, alias="uptime30d")
    p90_ms: float | None
    p95_ms: float | None
    error_rate_5xx: float = Field(ge=0, le=1, alias="errorRate5xx")
    request_count_24h: int = Field(alias="requestCount24h")
    last_health_check_at: datetime | None


class ErrorEntryRead(BaseModel):
    """One logged error response (AC-ADM-003.2). Holds no personal data."""

    model_config = _CAMEL

    time: datetime
    #: The route template, e.g. ``/api/v1/admin/users/{user_id}``.
    endpoint: str
    status: int
    code: str | None
    request_id: str | None


class ErrorPage(BaseModel):
    model_config = _CAMEL

    items: list[ErrorEntryRead]
    total: int
    limit: int
    offset: int


class AlertRead(BaseModel):
    """One period an alarm spent firing (AC-ADM-003.4, AC-ADM-003.5)."""

    model_config = _CAMEL

    name: str
    #: ``ALARM`` while it is still firing, ``OK`` once it cleared.
    state: str
    started_at: datetime
    ended_at: datetime | None


class AlertsRead(BaseModel):
    """``active`` drives the page banner; ``recent`` lists cleared alarms."""

    model_config = _CAMEL

    active: list[AlertRead]
    recent: list[AlertRead]
