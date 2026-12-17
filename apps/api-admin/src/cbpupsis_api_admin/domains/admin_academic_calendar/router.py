"""Academic calendar admin routes, mounted at /api/v1/admin/academic-calendar.

Every admin position reads every term (the calendar is university-wide). Only a
holder of ``ManageAcademicCalendar`` (the Registrar, BR-ENRL-002) writes; any
other admin gets 403 ``AUTH_INSUFFICIENT_ROLE``.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_academic_calendar import service
from cbpupsis_api_admin.domains.admin_academic_calendar.schemas import (
    PeriodExtensionWrite,
    TermCalendarList,
    TermCalendarRead,
    TermCalendarWrite,
)
from cbpupsis_api_admin.domains.admin_auth.dependencies import (
    AdminSession,
    require_admin_permission,
    require_admin_session,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.academic_calendar.constants import (
    MANAGE_ACADEMIC_CALENDAR,
)

router = APIRouter()

_WRITE_ERRORS = {
    403: {"description": "AUTH_INSUFFICIENT_ROLE: the caller is not the Registrar."},
    409: {
        "description": (
            "CALENDAR_PERIOD_CLOSED: a period that already ended would change. "
            "CALENDAR_TERM_ALREADY_EXISTS: the year and semester are taken."
        )
    },
    422: {
        "description": (
            "CALENDAR_DATES_OUT_OF_ORDER: `details.fields` names the two dates. "
            "VALIDATION_ERROR: a blank reason or a missing REGULAR period."
        )
    },
}


@router.get(
    "/terms",
    response_model=TermCalendarList,
    operation_id="list_admin_academic_calendar_terms",
)
async def list_terms(
    admin: AdminSession = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db),
) -> TermCalendarList:
    """Every term's calendar, current first, then newest first. Any admin."""
    return await service.list_terms(db)


@router.post(
    "/terms",
    response_model=TermCalendarRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_admin_academic_calendar_term",
    responses=_WRITE_ERRORS,
)
async def create_term(
    payload: TermCalendarWrite,
    admin: AdminSession = Depends(require_admin_permission(MANAGE_ACADEMIC_CALENDAR)),
    db: AsyncSession = Depends(get_db),
) -> TermCalendarRead:
    """Save a new term's calendar. Dates are checked for order; one audit row."""
    return await service.create_term(db, payload, actor_id=admin.id)


@router.put(
    "/terms/{term_id}",
    response_model=TermCalendarRead,
    operation_id="update_admin_academic_calendar_term",
    responses={
        404: {"description": "RESOURCE_NOT_FOUND: unknown term."},
        **_WRITE_ERRORS,
    },
)
async def update_term(
    term_id: uuid.UUID,
    payload: TermCalendarWrite,
    admin: AdminSession = Depends(require_admin_permission(MANAGE_ACADEMIC_CALENDAR)),
    db: AsyncSession = Depends(get_db),
) -> TermCalendarRead:
    """Replace a term's calendar. A period that already ended cannot change."""
    return await service.update_term(db, term_id, payload, actor_id=admin.id)


@router.post(
    "/terms/{term_id}/extensions",
    response_model=TermCalendarRead,
    operation_id="extend_admin_academic_calendar_period",
    responses={
        404: {"description": "RESOURCE_NOT_FOUND: unknown term."},
        **_WRITE_ERRORS,
    },
)
async def extend_period(
    term_id: uuid.UUID,
    payload: PeriodExtensionWrite,
    admin: AdminSession = Depends(require_admin_permission(MANAGE_ACADEMIC_CALENDAR)),
    db: AsyncSession = Depends(get_db),
) -> TermCalendarRead:
    """Move an open period's end, for example after a class suspension.

    The new end applies at once; the reason is kept in the audit trail.
    """
    return await service.extend_period(db, term_id, payload, actor_id=admin.id)
