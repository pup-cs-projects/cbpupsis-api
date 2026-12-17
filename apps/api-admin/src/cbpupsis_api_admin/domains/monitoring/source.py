"""Where the health figures, error log, and alarms are read from.

The service talks to :class:`MonitoringSource` only, so its rules (windows,
uptime, filters, the privacy scrub, the 503) are tested against an in-memory
fake. :class:`CloudWatchMonitoringSource` is the only code that reaches AWS.

Every figure comes from the app's own logs: the request log line and the
scheduled worker's health check are written in CloudWatch's embedded metric
format (``cbpupsis_core.metrics``), so CloudWatch holds them as metrics, and
the error log is a Logs Insights query over the same request lines. The alarms
are the two cbpupsis-infra defines on those metrics.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import boto3

from cbpupsis_api_admin.domains.monitoring.constants import (
    ALARM_STATE,
    DAY_SECONDS,
    ERROR_MIN_STATUS,
    MONTH_SECONDS,
    SUMMARY_WINDOW_SECONDS,
)
from cbpupsis_api_admin.domains.monitoring.exceptions import (
    MonitoringUnavailableError,
)
from cbpupsis_core.config import settings
from cbpupsis_core.metrics import (
    ENVIRONMENT_DIMENSION,
    HEALTH_CHECK_METRIC,
    REQUEST_5XX_METRIC,
    REQUEST_COUNT_METRIC,
    REQUEST_LATENCY_METRIC,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MetricTotals:
    """Raw totals the summary is computed from."""

    health_checks_passed_24h: float
    health_checks_passed_30d: float
    request_count_24h: float
    request_5xx_24h: float
    p90_ms: float | None
    p95_ms: float | None
    last_health_check_at: datetime | None


@dataclass(frozen=True)
class LoggedError:
    """One error response as its request log line recorded it."""

    time: datetime
    endpoint: str
    status: int
    code: str | None
    request_id: str | None


@dataclass(frozen=True)
class AlarmPeriod:
    """A stretch of time one alarm spent in the ALARM state."""

    name: str
    started_at: datetime
    ended_at: datetime | None


class MonitoringSource(Protocol):
    """What the monitoring service needs. Every method raises
    :class:`MonitoringUnavailableError` when it cannot answer."""

    async def metric_totals(self, *, now: datetime) -> MetricTotals: ...

    async def errors(
        self,
        *,
        start: datetime,
        end: datetime,
        code: str | None,
        status: int | None,
        max_rows: int,
    ) -> tuple[list[LoggedError], int]:
        """Newest first, at most ``max_rows`` rows, and the total that matched."""
        ...

    async def alarm_periods(
        self, *, since: datetime, now: datetime
    ) -> list[AlarmPeriod]: ...


class CloudWatchMonitoringSource:
    """Reads CloudWatch metrics, Logs Insights, and alarms. Blocking boto3 calls
    run in a thread; any failure becomes :class:`MonitoringUnavailableError`."""

    def __init__(
        self,
        *,
        cloudwatch: Any,
        logs: Any,
        log_groups: list[str],
        alarm_prefix: str | None,
        query_timeout_seconds: float,
    ) -> None:
        self._cloudwatch = cloudwatch
        self._logs = logs
        self._log_groups = log_groups
        self._alarm_prefix = alarm_prefix
        self._query_timeout = query_timeout_seconds

    async def _call(self, fn, /, **kwargs):
        try:
            return await asyncio.to_thread(fn, **kwargs)
        except Exception as error:  # botocore raises many unrelated types
            logger.warning(
                "monitoring.cloudwatch_unreachable",
                extra={"operation": getattr(fn, "__name__", "?")},
                exc_info=error,
            )
            raise MonitoringUnavailableError from None

    # ---------- metrics ----------

    def _metric(self, query_id: str, name: str, stat: str, period: int) -> dict:
        return {
            "Id": query_id,
            "MetricStat": {
                "Metric": {
                    "Namespace": settings.monitoring_namespace,
                    "MetricName": name,
                    "Dimensions": [
                        {"Name": ENVIRONMENT_DIMENSION, "Value": settings.environment}
                    ],
                },
                "Period": period,
                "Stat": stat,
            },
            "ReturnData": True,
        }

    async def _metric_data(self, queries: list[dict], start, end) -> dict[str, list]:
        results: dict[str, list] = {}
        token = None
        while True:
            kwargs: dict[str, Any] = {
                "MetricDataQueries": queries,
                "StartTime": start,
                "EndTime": end,
                "ScanBy": "TimestampDescending",
            }
            if token:
                kwargs["NextToken"] = token
            response = await self._call(self._cloudwatch.get_metric_data, **kwargs)
            for result in response.get("MetricDataResults", []):
                results.setdefault(result["Id"], []).extend(
                    zip(
                        result.get("Timestamps", []),
                        result.get("Values", []),
                        strict=False,
                    )
                )
            token = response.get("NextToken")
            if not token:
                return results

    async def metric_totals(self, *, now: datetime) -> MetricTotals:
        day = now - timedelta(seconds=SUMMARY_WINDOW_SECONDS)
        month = now - timedelta(seconds=MONTH_SECONDS)
        daily = await self._metric_data(
            [
                self._metric("ok24", HEALTH_CHECK_METRIC, "Sum", DAY_SECONDS),
                self._metric("req", REQUEST_COUNT_METRIC, "Sum", DAY_SECONDS),
                self._metric("err", REQUEST_5XX_METRIC, "Sum", DAY_SECONDS),
                self._metric("p90", REQUEST_LATENCY_METRIC, "p90", DAY_SECONDS),
                self._metric("p95", REQUEST_LATENCY_METRIC, "p95", DAY_SECONDS),
                self._metric("checks", HEALTH_CHECK_METRIC, "SampleCount", 60),
            ],
            day,
            now,
        )
        monthly = await self._metric_data(
            [self._metric("ok30", HEALTH_CHECK_METRIC, "Sum", DAY_SECONDS)],
            month,
            now,
        )

        def total(series: list) -> float:
            return float(sum(value for _ts, value in series))

        def single(series: list) -> float | None:
            return float(series[0][1]) if series else None

        checks = [ts for ts, value in daily.get("checks", []) if value > 0]
        return MetricTotals(
            health_checks_passed_24h=total(daily.get("ok24", [])),
            health_checks_passed_30d=total(monthly.get("ok30", [])),
            request_count_24h=total(daily.get("req", [])),
            request_5xx_24h=total(daily.get("err", [])),
            p90_ms=single(daily.get("p90", [])),
            p95_ms=single(daily.get("p95", [])),
            last_health_check_at=max(checks) if checks else None,
        )

    # ---------- error log ----------

    async def _insights(self, query: str, start: datetime, end: datetime, limit: int):
        if not self._log_groups:
            raise MonitoringUnavailableError
        started = await self._call(
            self._logs.start_query,
            logGroupNames=self._log_groups,
            startTime=int(start.timestamp()),
            endTime=int(end.timestamp()),
            queryString=query,
            limit=limit,
        )
        deadline = time.monotonic() + self._query_timeout
        while True:
            response = await self._call(
                self._logs.get_query_results, queryId=started["queryId"]
            )
            status = response.get("status")
            if status == "Complete":
                return [
                    {field["field"]: field["value"] for field in row}
                    for row in response.get("results", [])
                ]
            if status in {"Failed", "Cancelled", "Timeout"}:
                raise MonitoringUnavailableError
            if time.monotonic() > deadline:
                raise MonitoringUnavailableError
            await asyncio.sleep(0.25)

    async def errors(
        self,
        *,
        start: datetime,
        end: datetime,
        code: str | None,
        status: int | None,
        max_rows: int,
    ) -> tuple[list[LoggedError], int]:
        # ``code`` is checked against ERROR_CODE_PATTERN and ``status`` is an
        # int before either reaches here, so neither can change the query.
        conditions = [
            'message = "request.completed"',
            f"status_code >= {ERROR_MIN_STATUS}",
        ]
        if status is not None:
            conditions.append(f"status_code = {int(status)}")
        if code is not None:
            conditions.append(f'code = "{code}"')
        where = " and ".join(conditions)
        rows_query = (
            "fields @timestamp, path, status_code, code, request_id"
            f" | filter {where} | sort @timestamp desc | limit {max_rows}"
        )
        count_query = f"filter {where} | stats count(*) as total"
        rows, counted = await asyncio.gather(
            self._insights(rows_query, start, end, max_rows),
            self._insights(count_query, start, end, 1),
        )
        total = int(float(counted[0].get("total", 0))) if counted else 0
        return [_logged_error(row) for row in rows], total

    # ---------- alarms ----------

    async def alarm_periods(
        self, *, since: datetime, now: datetime
    ) -> list[AlarmPeriod]:
        if not self._alarm_prefix:
            raise MonitoringUnavailableError
        described = await self._call(
            self._cloudwatch.describe_alarms,
            AlarmNamePrefix=self._alarm_prefix,
            AlarmTypes=["MetricAlarm", "CompositeAlarm"],
        )
        alarms = [
            *described.get("MetricAlarms", []),
            *described.get("CompositeAlarms", []),
        ]
        periods: list[AlarmPeriod] = []
        for alarm in alarms:
            history = await self._call(
                self._cloudwatch.describe_alarm_history,
                AlarmName=alarm["AlarmName"],
                HistoryItemType="StateUpdate",
                StartDate=since,
                EndDate=now,
                ScanBy="TimestampAscending",
            )
            periods.extend(
                _alarm_periods(
                    alarm["AlarmName"],
                    alarm.get("StateValue"),
                    alarm.get("StateUpdatedTimestamp"),
                    history.get("AlarmHistoryItems", []),
                )
            )
        return periods


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace(" ", "T"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _logged_error(row: dict[str, str]) -> LoggedError:
    code = row.get("code")
    return LoggedError(
        time=_parse_time(row["@timestamp"]),
        endpoint=row.get("path") or "<unmatched>",
        status=int(float(row.get("status_code", 0))),
        code=code if code and code != "null" else None,
        request_id=row.get("request_id"),
    )


def _alarm_periods(
    name: str,
    state: str | None,
    state_since: datetime | None,
    history: list[dict],
) -> list[AlarmPeriod]:
    """Turn an alarm's state changes into the periods it spent firing."""
    periods: list[AlarmPeriod] = []
    started: datetime | None = None
    for item in history:
        data = json.loads(item.get("HistoryData") or "{}")
        new_state = data.get("newState", {}).get("stateValue")
        when = item["Timestamp"]
        if new_state == ALARM_STATE and started is None:
            started = when
        elif new_state != ALARM_STATE and started is not None:
            periods.append(AlarmPeriod(name=name, started_at=started, ended_at=when))
            started = None
    if state == ALARM_STATE:
        periods.append(
            AlarmPeriod(name=name, started_at=started or state_since, ended_at=None)
        )
    elif started is not None:
        # The history window ended mid-alarm but the alarm is no longer firing.
        periods.append(AlarmPeriod(name=name, started_at=started, ended_at=state_since))
    return [period for period in periods if period.started_at is not None]


def get_monitoring_source() -> MonitoringSource:
    """The CloudWatch source. Tests override this dependency with a fake."""
    return CloudWatchMonitoringSource(
        cloudwatch=boto3.client("cloudwatch"),
        logs=boto3.client("logs"),
        log_groups=[
            group.strip()
            for group in (settings.monitoring_log_groups or "").split(",")
            if group.strip()
        ],
        alarm_prefix=settings.monitoring_alarm_prefix,
        query_timeout_seconds=settings.monitoring_query_timeout_seconds,
    )
