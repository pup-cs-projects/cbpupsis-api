"""Rules of the Superadmin monitoring page (US-ADM-003).

Reads only: no SQL and no writes. The figures come from a
:class:`~cbpupsis_api_admin.domains.monitoring.source.MonitoringSource`; this
module turns them into the summary, validates and applies the error log's
filters, scrubs personal data, and splits alarms into active and recent.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.monitoring.constants import (
    ALARM_STATE,
    ALERT_HISTORY_SECONDS,
    DAY_SECONDS,
    ERROR_CODE_PATTERN,
    ERROR_DEFAULT_WINDOW_SECONDS,
    ERROR_MAX_ROWS,
    ERROR_MAX_WINDOW_SECONDS,
    ERROR_MIN_STATUS,
    MONTH_SECONDS,
    OK_STATE,
    PERSONAL_DATA_PATTERNS,
    REDACTED,
    REQUEST_ID_PATTERN,
)
from cbpupsis_api_admin.domains.monitoring.exceptions import (
    InvalidMonitoringQueryError,
)
from cbpupsis_api_admin.domains.monitoring.schemas import (
    AlertRead,
    AlertsRead,
    ErrorEntryRead,
    ErrorPage,
    HealthSummaryRead,
)
from cbpupsis_api_admin.domains.monitoring.source import (
    LoggedError,
    MonitoringSource,
)
from cbpupsis_core.config import settings
from cbpupsis_shared.domains.auth import client as auth_client


def _now() -> datetime:
    return datetime.now(UTC)


def _uptime(passed: float, window_seconds: int) -> float:
    """Share of the health checks expected in the window that passed.

    A check that never ran (the worker or the database was down) counts as
    failed, so an outage cannot read as 100 percent.
    """
    expected = window_seconds / settings.health_check_interval_seconds
    return round(min(max(passed / expected, 0.0), 1.0), 6)


async def get_summary(
    db: AsyncSession, source: MonitoringSource, *, actor_id: uuid.UUID
) -> HealthSummaryRead:
    """AC-ADM-003.1: uptime (24 hours, 30 days), p90/p95, 5xx rate, last check."""
    await auth_client.require_superadmin_actor(db, actor_id)
    totals = await source.metric_totals(now=_now())
    requests = totals.request_count_24h
    return HealthSummaryRead(
        uptime_24h=_uptime(totals.health_checks_passed_24h, DAY_SECONDS),
        uptime_30d=_uptime(totals.health_checks_passed_30d, MONTH_SECONDS),
        p90_ms=totals.p90_ms,
        p95_ms=totals.p95_ms,
        error_rate_5xx=round(totals.request_5xx_24h / requests, 6) if requests else 0.0,
        request_count_24h=int(requests),
        last_health_check_at=totals.last_health_check_at,
    )


def _scrub(value: str) -> str:
    for pattern in PERSONAL_DATA_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return value


def _entry(error: LoggedError) -> ErrorEntryRead:
    """An error row with no personal data (AC-ADM-003.2, SRS 4.2).

    The endpoint is already a route template, and the request id one the
    middleware generated; both are checked anyway, because a client-supplied
    ``X-Request-ID`` or an unmatched path could carry a student number.
    """
    request_id = error.request_id
    if request_id is not None and not REQUEST_ID_PATTERN.match(request_id):
        request_id = None
    code = error.code if error.code and ERROR_CODE_PATTERN.match(error.code) else None
    return ErrorEntryRead(
        time=error.time,
        endpoint=_scrub(error.endpoint),
        status=error.status,
        code=code,
        request_id=request_id,
    )


async def list_errors(
    db: AsyncSession,
    source: MonitoringSource,
    *,
    actor_id: uuid.UUID,
    start: datetime | None,
    end: datetime | None,
    code: str | None,
    status: int | None,
    limit: int,
    offset: int,
) -> ErrorPage:
    """AC-ADM-003.2 and .3: logged errors, newest first, filtered.

    ``from`` after ``to`` is 400 ``INVALID_INPUT``, as is a window wider than
    30 days, a malformed code, a status that is not an error status, or a page
    past the 10,000th row.
    """
    await auth_client.require_superadmin_actor(db, actor_id)
    end = _aware(end) if end is not None else _now()
    start = (
        _aware(start)
        if start is not None
        else end - timedelta(seconds=ERROR_DEFAULT_WINDOW_SECONDS)
    )
    if start > end:
        raise InvalidMonitoringQueryError("'from' must not be after 'to'", "from")
    if (end - start).total_seconds() > ERROR_MAX_WINDOW_SECONDS:
        raise InvalidMonitoringQueryError(
            "The date range may span at most 30 days", "from"
        )
    if code is not None and not ERROR_CODE_PATTERN.match(code):
        raise InvalidMonitoringQueryError("Unknown error code format", "code")
    if status is not None and not ERROR_MIN_STATUS <= status <= 599:
        raise InvalidMonitoringQueryError(
            "Status must be an error status from 400 to 599", "status"
        )
    if offset + limit > ERROR_MAX_ROWS:
        raise InvalidMonitoringQueryError(
            f"Only the newest {ERROR_MAX_ROWS} errors can be paged", "offset"
        )
    rows, total = await source.errors(
        start=start,
        end=end,
        code=code.upper() if code else None,
        status=status,
        max_rows=offset + limit,
    )
    return ErrorPage(
        items=[_entry(row) for row in rows[offset : offset + limit]],
        total=total,
        limit=limit,
        offset=offset,
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def list_alerts(
    db: AsyncSession, source: MonitoringSource, *, actor_id: uuid.UUID
) -> AlertsRead:
    """AC-ADM-003.4 and .5: firing alarms (the banner) and cleared ones."""
    await auth_client.require_superadmin_actor(db, actor_id)
    now = _now()
    periods = await source.alarm_periods(
        since=now - timedelta(seconds=ALERT_HISTORY_SECONDS), now=now
    )
    alerts = sorted(
        (
            AlertRead(
                name=period.name,
                state=ALARM_STATE if period.ended_at is None else OK_STATE,
                started_at=period.started_at,
                ended_at=period.ended_at,
            )
            for period in periods
        ),
        key=lambda alert: alert.started_at,
        reverse=True,
    )
    return AlertsRead(
        active=[alert for alert in alerts if alert.ended_at is None],
        recent=[alert for alert in alerts if alert.ended_at is not None],
    )
