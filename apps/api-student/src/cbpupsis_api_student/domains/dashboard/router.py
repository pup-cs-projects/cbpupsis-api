"""HTTP routing for student landing dashboard, mounted at /api/v1/student."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.dashboard import service
from cbpupsis_api_student.domains.dashboard.constants import (
    DEFAULT_LIMIT,
    READ_DASHBOARD,
)
from cbpupsis_api_student.domains.dashboard.schemas import StudentDashboardResponse
from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission

router = APIRouter()


@router.get(
    "/dashboard",
    response_model=StudentDashboardResponse,
    operation_id="get_student_dashboard",
)
async def get_student_dashboard(
    response: Response,
    semester: str | None = Query(None, description="Target semester name"),
    year: str | None = Query(None, description="Target academic year (YYYY-YYYY)"),
    announcement_limit: int = Query(DEFAULT_LIMIT, alias="announcementLimit"),
    event_limit: int = Query(DEFAULT_LIMIT, alias="eventLimit"),
    activity_limit: int = Query(DEFAULT_LIMIT, alias="activityLimit"),
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(READ_DASHBOARD)),
    db: AsyncSession = Depends(get_db),
) -> StudentDashboardResponse:
    """Return the signed-in student's dashboard (US-STU-001).

    The student is taken from the session, so there is no id to tamper with. A
    panel that could not be read is named in ``panel_errors``; its value is null
    or empty, never made up.
    """
    response.headers["Cache-Control"] = "private, no-store"
    return await service.get_dashboard(
        db,
        user=user,
        semester=semester,
        year=year,
        announcement_limit=announcement_limit,
        event_limit=event_limit,
        activity_limit=activity_limit,
    )
