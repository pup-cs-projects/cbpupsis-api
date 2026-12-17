"""The academic calendar read for any signed-in user, at /api/v1/academic-calendar.

The Registrar's write routes are served by the admin app only
(``cbpupsis_api_admin.domains.admin_academic_calendar``).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.academic_calendar import service
from cbpupsis_shared.domains.academic_calendar.schemas import CurrentCalendarRead
from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user

router = APIRouter()


@router.get(
    "/terms",
    response_model=CurrentCalendarRead,
    operation_id="get_academic_calendar_terms",
)
async def read_current_and_next_terms(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CurrentCalendarRead:
    """The current and next term's dates, periods, and holidays (US-ACAD-003).

    Open to every signed-in role. Dates are Philippine dates; each end date is
    inclusive through 23:59:59 Asia/Manila, and `startsAt`/`endsAt` give the UTC
    instants.
    """
    return await service.current_and_next(db)
