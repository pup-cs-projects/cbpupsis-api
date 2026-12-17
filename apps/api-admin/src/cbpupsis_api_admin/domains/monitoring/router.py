"""Superadmin system health; mounted beneath /api/v1/superadmin/monitoring.

Read-only. Two checks on every endpoint, as in ``superadmin_ops``: a Superadmin
session first (so an Admin session is refused with SUPERADMIN_ROLE_REQUIRED),
then ``ReadSystemHealth``; the service re-checks the live Superadmin actor.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.monitoring import service
from cbpupsis_api_admin.domains.monitoring.constants import (
    ERROR_PAGE_MAX,
    READ_SYSTEM_HEALTH,
)
from cbpupsis_api_admin.domains.monitoring.schemas import (
    AlertsRead,
    ErrorPage,
    HealthSummaryRead,
)
from cbpupsis_api_admin.domains.monitoring.source import (
    MonitoringSource,
    get_monitoring_source,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import (
    CurrentUser,
    require_superadmin_session,
)
from cbpupsis_shared.domains.iam.dependencies import require_permission

router = APIRouter(dependencies=[Depends(require_superadmin_session)])


@router.get("/summary", response_model=HealthSummaryRead)
async def get_summary(
    actor: CurrentUser = Depends(require_permission(READ_SYSTEM_HEALTH)),
    db: AsyncSession = Depends(get_db),
    source: MonitoringSource = Depends(get_monitoring_source),
) -> HealthSummaryRead:
    """Uptime (24 hours, 30 days), p90/p95 latency and 5xx rate (24 hours),
    and the last health check. 503 ``SERVICE_UNAVAILABLE`` when CloudWatch
    cannot be read: never empty numbers."""
    return await service.get_summary(db, source, actor_id=actor.id)


@router.get("/errors", response_model=ErrorPage)
async def list_errors(
    start: datetime | None = Query(
        default=None, alias="from", description="Default: 7 days before `to`."
    ),
    end: datetime | None = Query(default=None, alias="to", description="Default: now."),
    code: str | None = Query(default=None, description="An error code."),
    status: int | None = Query(default=None, description="An HTTP status, 400-599."),
    limit: int = Query(default=50, ge=1, le=ERROR_PAGE_MAX),
    offset: int = Query(default=0, ge=0),
    actor: CurrentUser = Depends(require_permission(READ_SYSTEM_HEALTH)),
    db: AsyncSession = Depends(get_db),
    source: MonitoringSource = Depends(get_monitoring_source),
) -> ErrorPage:
    """Logged error responses (status 400 and up), newest first. Each entry has
    `time`, `endpoint` (route template), `status`, `code`, `requestId`; no
    personal data. 400 ``INVALID_INPUT`` when `from` is after `to`."""
    return await service.list_errors(
        db,
        source,
        actor_id=actor.id,
        start=start,
        end=end,
        code=code,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/alerts", response_model=AlertsRead)
async def list_alerts(
    actor: CurrentUser = Depends(require_permission(READ_SYSTEM_HEALTH)),
    db: AsyncSession = Depends(get_db),
    source: MonitoringSource = Depends(get_monitoring_source),
) -> AlertsRead:
    """Firing alarms (`active`, for the banner) and alarms that fired and
    cleared in the last 30 days (`recent`), newest first."""
    return await service.list_alerts(db, source, actor_id=actor.id)
