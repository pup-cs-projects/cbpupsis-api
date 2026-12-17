"""US-ADM-003 acceptance checks: health metrics, the error log, and alarms.

No AWS call runs here. The endpoints read a :class:`FakeSource` through the
``get_monitoring_source`` dependency; the CloudWatch adapter is exercised with
stub boto3 clients that return canned responses or raise the error botocore
raises when the endpoint cannot be reached.

AC-ADM-003.4's alarm half (the email when an alarm fires) lives in
cbpupsis-infra and is forced once in staging; here it is the banner data:
an alarm still firing is listed under ``active``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import select

from cbpupsis_api_admin.domains.monitoring.constants import READ_SYSTEM_HEALTH
from cbpupsis_api_admin.domains.monitoring.exceptions import (
    MonitoringUnavailableError,
)
from cbpupsis_api_admin.domains.monitoring.source import (
    AlarmPeriod,
    CloudWatchMonitoringSource,
    LoggedError,
    MetricTotals,
    get_monitoring_source,
)
from cbpupsis_database.models.iam import Group
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    CHAIR_GROUP,
    DEAN_GROUP,
    FACULTY_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
)
from cbpupsis_shared.domains.users import service as users_service
from main import app

BASE = "/api/v1/superadmin/monitoring"
NOW = datetime.now(UTC).replace(microsecond=0)
STUDENT_NUMBER = "2024-00001-MN-0"
REQUEST_ID = "0b0e7c1a-5a7d-4c55-9f0a-1d2b3c4d5e6f"


class FakeSource:
    """In-memory MonitoringSource; records the error query it was asked."""

    def __init__(self) -> None:
        self.totals = MetricTotals(
            health_checks_passed_24h=1440,
            health_checks_passed_30d=43200 - 432,
            request_count_24h=1000,
            request_5xx_24h=5,
            p90_ms=180.0,
            p95_ms=320.5,
            last_health_check_at=NOW - timedelta(seconds=40),
        )
        self.logged: list[LoggedError] = []
        self.periods: list[AlarmPeriod] = []
        self.error_queries: list[dict] = []
        self.unreachable = False

    def _check(self) -> None:
        if self.unreachable:
            raise MonitoringUnavailableError

    async def metric_totals(self, *, now):
        self._check()
        return self.totals

    async def errors(self, *, start, end, code, status, max_rows):
        self._check()
        self.error_queries.append(
            {"start": start, "end": end, "code": code, "status": status}
        )
        rows = [
            row
            for row in sorted(self.logged, key=lambda r: r.time, reverse=True)
            if start <= row.time <= end
            and (code is None or row.code == code)
            and (status is None or row.status == status)
        ]
        return rows[:max_rows], len(rows)

    async def alarm_periods(self, *, since, now):
        self._check()
        return self.periods


@pytest.fixture
def source(client) -> FakeSource:
    fake = FakeSource()
    app.dependency_overrides[get_monitoring_source] = lambda: fake
    return fake


@pytest.fixture
async def superadmin(superadmin_headers, registered_user, grant) -> dict[str, str]:
    await grant(uuid.UUID(registered_user["id"]), READ_SYSTEM_HEALTH)
    return superadmin_headers


def _error(minutes_ago: int, **changes) -> LoggedError:
    fields = {
        "time": NOW - timedelta(minutes=minutes_ago),
        "endpoint": "/api/v1/admin/users/{user_id}",
        "status": 500,
        "code": None,
        "request_id": REQUEST_ID,
        **changes,
    }
    return LoggedError(**fields)


# ---------- AC-ADM-003.1 ----------


async def test_ac_adm_003_1_summary_returns_every_figure(client, superadmin, source):
    response = await client.get(f"{BASE}/summary", headers=superadmin)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "uptime24h",
        "uptime30d",
        "p90Ms",
        "p95Ms",
        "errorRate5xx",
        "requestCount24h",
        "lastHealthCheckAt",
    }
    assert body["uptime24h"] == 1.0
    assert body["uptime30d"] == 0.99
    assert (body["p90Ms"], body["p95Ms"]) == (180.0, 320.5)
    assert body["errorRate5xx"] == 0.005
    assert body["requestCount24h"] == 1000
    assert datetime.fromisoformat(body["lastHealthCheckAt"]) == (
        source.totals.last_health_check_at
    )


async def test_ac_adm_003_1_checks_that_never_ran_count_as_downtime(
    client, superadmin, source
):
    source.totals = MetricTotals(
        health_checks_passed_24h=720,
        health_checks_passed_30d=0,
        request_count_24h=0,
        request_5xx_24h=0,
        p90_ms=None,
        p95_ms=None,
        last_health_check_at=None,
    )

    body = (await client.get(f"{BASE}/summary", headers=superadmin)).json()

    assert body["uptime24h"] == 0.5
    assert body["uptime30d"] == 0.0
    assert body["errorRate5xx"] == 0.0
    assert body["p90Ms"] is None and body["lastHealthCheckAt"] is None


@pytest.mark.parametrize("route", ["/summary", "/errors", "/alerts"])
async def test_ac_adm_003_1_cloudwatch_unreachable_is_503_never_empty_numbers(
    client, superadmin, source, route
):
    source.unreachable = True

    response = await client.get(BASE + route, headers=superadmin)

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"
    assert "uptime24h" not in response.json()


# ---------- AC-ADM-003.2 ----------


async def test_ac_adm_003_2_errors_are_newest_first_with_every_field(
    client, superadmin, source
):
    source.logged = [
        _error(30, status=503, code="SERVICE_UNAVAILABLE"),
        _error(5, status=404, code="RESOURCE_NOT_FOUND"),
    ]

    response = await client.get(f"{BASE}/errors", headers=superadmin)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    first, second = body["items"]
    assert set(first) == {"time", "endpoint", "status", "code", "requestId"}
    assert (first["status"], first["code"]) == (404, "RESOURCE_NOT_FOUND")
    assert first["endpoint"] == "/api/v1/admin/users/{user_id}"
    assert first["requestId"] == REQUEST_ID
    assert datetime.fromisoformat(first["time"]) > datetime.fromisoformat(
        second["time"]
    )


async def test_ac_adm_003_2_a_student_number_in_the_request_is_not_shown(
    client, superadmin, source
):
    # An unmatched raw path and a client-supplied X-Request-ID both carrying a
    # student number, and an email address.
    source.logged = [
        _error(
            1,
            endpoint=f"/api/v1/student/records/{STUDENT_NUMBER}?email=ana@example.com",
            request_id=STUDENT_NUMBER,
        )
    ]

    response = await client.get(f"{BASE}/errors", headers=superadmin)

    assert response.status_code == 200, response.text
    assert STUDENT_NUMBER not in response.text
    assert "ana@example.com" not in response.text
    [entry] = response.json()["items"]
    assert entry["requestId"] is None
    assert "[redacted]" in entry["endpoint"]


# ---------- AC-ADM-003.3 ----------


async def test_ac_adm_003_3_filters_by_code_status_and_date_range(
    client, superadmin, source
):
    source.logged = [
        _error(10, status=500, code=None),
        _error(20, status=409, code="USER_ALREADY_EXISTS"),
        _error(60 * 24 * 3, status=409, code="USER_ALREADY_EXISTS"),
    ]
    start = (NOW - timedelta(days=1)).isoformat()

    by_code = await client.get(
        f"{BASE}/errors",
        headers=superadmin,
        params={"code": "USER_ALREADY_EXISTS", "from": start},
    )
    by_status = await client.get(
        f"{BASE}/errors", headers=superadmin, params={"status": 500}
    )

    assert [e["code"] for e in by_code.json()["items"]] == ["USER_ALREADY_EXISTS"]
    assert by_code.json()["total"] == 1
    assert [e["status"] for e in by_status.json()["items"]] == [500]
    assert source.error_queries[0]["code"] == "USER_ALREADY_EXISTS"
    assert source.error_queries[1]["status"] == 500


async def test_ac_adm_003_3_pages_with_limit_and_offset(client, superadmin, source):
    source.logged = [_error(minutes) for minutes in range(1, 6)]

    response = await client.get(
        f"{BASE}/errors", headers=superadmin, params={"limit": 2, "offset": 2}
    )

    body = response.json()
    assert (body["total"], body["limit"], body["offset"]) == (5, 2, 2)
    assert [datetime.fromisoformat(e["time"]) for e in body["items"]] == [
        NOW - timedelta(minutes=3),
        NOW - timedelta(minutes=4),
    ]


async def test_ac_adm_003_3_from_after_to_is_400_invalid_input(
    client, superadmin, source
):
    response = await client.get(
        f"{BASE}/errors",
        headers=superadmin,
        params={
            "from": NOW.isoformat(),
            "to": (NOW - timedelta(hours=1)).isoformat(),
        },
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "INVALID_INPUT"
    assert response.json()["field"] == "from"
    assert source.error_queries == []


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"code": 'X" or 1=1'}, "code"),
        ({"status": 200}, "status"),
        ({"from": (NOW - timedelta(days=31)).isoformat()}, "from"),
        ({"offset": 9_990, "limit": 50}, "offset"),
    ],
)
async def test_ac_adm_003_3_an_invalid_filter_is_400(
    client, superadmin, source, params, field
):
    response = await client.get(f"{BASE}/errors", headers=superadmin, params=params)

    assert response.status_code == 400, response.text
    assert response.json()["field"] == field


# ---------- AC-ADM-003.4 and AC-ADM-003.5 ----------


async def test_ac_adm_003_4_a_firing_alarm_is_active_for_the_banner(
    client, superadmin, source
):
    source.periods = [
        AlarmPeriod(
            name="cbpupsis-staging-5xx-rate",
            started_at=NOW - timedelta(minutes=7),
            ended_at=None,
        )
    ]

    body = (await client.get(f"{BASE}/alerts", headers=superadmin)).json()

    assert body["recent"] == []
    [active] = body["active"]
    assert active["name"] == "cbpupsis-staging-5xx-rate"
    assert active["state"] == "ALARM"
    assert active["endedAt"] is None
    assert active["startedAt"]


async def test_ac_adm_003_5_a_cleared_alarm_is_recent_with_start_and_end(
    client, superadmin, source
):
    source.periods = [
        AlarmPeriod(
            name="cbpupsis-staging-health-check",
            started_at=NOW - timedelta(hours=3),
            ended_at=NOW - timedelta(hours=2),
        ),
        AlarmPeriod(
            name="cbpupsis-staging-5xx-rate",
            started_at=NOW - timedelta(hours=1),
            ended_at=NOW - timedelta(minutes=50),
        ),
    ]

    body = (await client.get(f"{BASE}/alerts", headers=superadmin)).json()

    assert body["active"] == []
    assert [a["name"] for a in body["recent"]] == [
        "cbpupsis-staging-5xx-rate",
        "cbpupsis-staging-health-check",
    ]
    assert {a["state"] for a in body["recent"]} == {"OK"}
    assert all(a["startedAt"] and a["endedAt"] for a in body["recent"])


# ---------- AC-ADM-003.6 ----------

SCOPE = {
    "registrar": (REGISTRAR_GROUP, "admin"),
    "dean": (DEAN_GROUP, "admin"),
    "chair": (CHAIR_GROUP, "admin"),
    "faculty": (FACULTY_GROUP, "faculty"),
    "student": (STUDENT_GROUP, "student"),
}


@pytest.mark.parametrize("role", list(SCOPE))
@pytest.mark.parametrize("route", ["/summary", "/errors", "/alerts"])
async def test_ac_adm_003_6_non_superadmin_sessions_get_403(
    client, db, make_user, role_groups, source, role, route
):
    group_name, session_role = SCOPE[role]
    user = await make_user(f"{role}@example.com")
    await users_service.mark_email_verified(db, user.id)
    group = await db.scalar(select(Group).where(Group.name == group_name))
    await iam_service.add_user_to_group(db, user.id, group.id)
    # Even holding the permission, only a Superadmin session may read it.
    await iam_service.create_permission(db, action=READ_SYSTEM_HEALTH)
    policy = await iam_service.create_policy(
        db, name=f"{role}-health", permission_actions=[READ_SYSTEM_HEALTH]
    )
    await iam_service.attach_policy_to_user(db, user.id, policy.id)
    pair = await auth_service.issue_role_session(
        db, user.id, role=session_role, mfa=True, ip_address="127.0.0.1"
    )

    response = await client.get(
        BASE + route, headers={"Authorization": f"Bearer {pair.access_token}"}
    )

    assert response.status_code == 403, response.text


async def test_ac_adm_003_6_superadmin_without_the_permission_gets_403(
    client, superadmin_headers, source
):
    response = await client.get(f"{BASE}/summary", headers=superadmin_headers)

    assert response.status_code == 403, response.text


# ---------- the CloudWatch adapter, against stub clients ----------


class StubCloudWatch:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict] = []

    def _maybe_fail(self):
        if self.fail:
            raise EndpointConnectionError(endpoint_url="https://monitoring.invalid")

    def get_metric_data(self, **kwargs):
        self._maybe_fail()
        self.calls.append(kwargs)
        values = {
            "ok24": [1400.0],
            "req": [600.0, 400.0],
            "err": [10.0],
            "p90": [150.0],
            "p95": [300.0],
            "ok30": [40000.0],
        }
        checks_at = [NOW - timedelta(minutes=1), NOW - timedelta(minutes=2)]
        results = []
        for query in kwargs["MetricDataQueries"]:
            if query["Id"] == "checks":
                results.append(
                    {"Id": "checks", "Timestamps": checks_at, "Values": [1.0, 1.0]}
                )
            else:
                series = values[query["Id"]]
                results.append(
                    {
                        "Id": query["Id"],
                        "Timestamps": [NOW] * len(series),
                        "Values": series,
                    }
                )
        return {"MetricDataResults": results}

    def describe_alarms(self, **kwargs):
        self._maybe_fail()
        return {
            "MetricAlarms": [
                {
                    "AlarmName": "cbpupsis-staging-5xx-rate",
                    "StateValue": "ALARM",
                    "StateUpdatedTimestamp": NOW - timedelta(minutes=5),
                },
                {
                    "AlarmName": "cbpupsis-staging-health-check",
                    "StateValue": "OK",
                    "StateUpdatedTimestamp": NOW - timedelta(hours=1),
                },
            ]
        }

    def describe_alarm_history(self, **kwargs):
        def item(minutes_ago, state):
            return {
                "Timestamp": NOW - timedelta(minutes=minutes_ago),
                "HistoryData": json.dumps({"newState": {"stateValue": state}}),
            }

        if kwargs["AlarmName"].endswith("5xx-rate"):
            return {"AlarmHistoryItems": [item(5, "ALARM")]}
        return {"AlarmHistoryItems": [item(120, "ALARM"), item(60, "OK")]}


class StubLogs:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def start_query(self, **kwargs):
        self.queries.append(kwargs["queryString"])
        return {"queryId": str(len(self.queries))}

    def get_query_results(self, *, queryId):
        if queryId == "2":
            return {
                "status": "Complete",
                "results": [[{"field": "total", "value": "1"}]],
            }
        return {
            "status": "Complete",
            "results": [
                [
                    {"field": "@timestamp", "value": "2026-12-17 01:02:03.000"},
                    {"field": "path", "value": "/api/v1/admin/users"},
                    {"field": "status_code", "value": "500"},
                    {"field": "request_id", "value": REQUEST_ID},
                ]
            ],
        }


def _adapter(cloudwatch, logs=None, *, groups=("/aws/lambda/api",), prefix="cbp-"):
    return CloudWatchMonitoringSource(
        cloudwatch=cloudwatch,
        logs=logs or StubLogs(),
        log_groups=list(groups),
        alarm_prefix=prefix,
        query_timeout_seconds=1.0,
    )


async def test_ac_adm_003_1_adapter_totals_the_cloudwatch_series():
    totals = await _adapter(StubCloudWatch()).metric_totals(now=NOW)

    assert totals.health_checks_passed_24h == 1400
    assert totals.health_checks_passed_30d == 40000
    assert (totals.request_count_24h, totals.request_5xx_24h) == (1000, 10)
    assert (totals.p90_ms, totals.p95_ms) == (150.0, 300.0)
    assert totals.last_health_check_at == NOW - timedelta(minutes=1)


async def test_ac_adm_003_1_adapter_maps_an_unreachable_endpoint_to_503():
    with pytest.raises(MonitoringUnavailableError):
        await _adapter(StubCloudWatch(fail=True)).metric_totals(now=NOW)
    with pytest.raises(MonitoringUnavailableError):
        await _adapter(StubCloudWatch(fail=True)).alarm_periods(since=NOW, now=NOW)


async def test_ac_adm_003_1_unconfigured_log_groups_or_alarms_are_503():
    with pytest.raises(MonitoringUnavailableError):
        await _adapter(StubCloudWatch(), groups=()).errors(
            start=NOW, end=NOW, code=None, status=None, max_rows=10
        )
    with pytest.raises(MonitoringUnavailableError):
        await _adapter(StubCloudWatch(), prefix=None).alarm_periods(since=NOW, now=NOW)


async def test_ac_adm_003_3_adapter_queries_the_request_log_lines():
    logs = StubLogs()

    rows, total = await _adapter(StubCloudWatch(), logs).errors(
        start=NOW - timedelta(days=1),
        end=NOW,
        code="USER_ALREADY_EXISTS",
        status=409,
        max_rows=50,
    )

    assert total == 1
    [row] = rows
    assert (row.status, row.code, row.request_id) == (500, None, REQUEST_ID)
    assert row.time.tzinfo is not None
    query = logs.queries[0]
    assert 'message = "request.completed"' in query
    assert 'code = "USER_ALREADY_EXISTS"' in query
    assert "status_code = 409" in query
    assert "sort @timestamp desc" in query


async def test_ac_adm_003_5_adapter_builds_alarm_periods_from_history():
    periods = await _adapter(StubCloudWatch()).alarm_periods(
        since=NOW - timedelta(days=30), now=NOW
    )

    by_name = {period.name: period for period in periods}
    assert by_name["cbpupsis-staging-5xx-rate"].ended_at is None
    cleared = by_name["cbpupsis-staging-health-check"]
    assert cleared.started_at == NOW - timedelta(minutes=120)
    assert cleared.ended_at == NOW - timedelta(minutes=60)


# ---------- where the figures come from ----------


async def test_ac_adm_003_2_request_log_line_carries_code_and_metrics(
    client, superadmin, source, caplog
):
    caplog.set_level(logging.INFO, logger="cbpupsis_core.middleware.http")

    await client.get(
        f"{BASE}/errors",
        headers=superadmin,
        params={"from": NOW.isoformat(), "to": (NOW - timedelta(1)).isoformat()},
    )

    [record] = [
        r
        for r in caplog.records
        if r.getMessage() == "request.completed" and r.path.endswith("/errors")
    ]
    assert record.status_code == 400
    assert record.code == "INVALID_INPUT"
    assert record.RequestCount == 1 and record.Request5xx == 0
    metrics = record._aws["CloudWatchMetrics"][0]["Metrics"]
    assert {m["Name"] for m in metrics} == {
        "RequestCount",
        "Request5xx",
        "RequestLatency",
    }


async def test_ac_adm_003_4_a_failed_health_check_publishes_a_zero(monkeypatch):
    from cbpupsis_shared import worker

    class Unreachable:
        def connect(self):
            raise OSError("database unreachable")

    logged: list[tuple[str, dict]] = []
    monkeypatch.setattr(worker, "engine", Unreachable())
    monkeypatch.setattr(
        worker.logger, "info", lambda msg, extra=None: logged.append((msg, extra))
    )
    monkeypatch.setattr(worker.logger, "warning", lambda *args, **kwargs: None)

    assert await worker.health_check() is False

    [extra] = [extra for msg, extra in logged if msg == "health.check"]
    assert extra["ok"] is False
    assert extra["HealthCheck"] == 0
    assert extra["_aws"]["CloudWatchMetrics"][0]["Metrics"] == [
        {"Name": "HealthCheck", "Unit": "Count"}
    ]
