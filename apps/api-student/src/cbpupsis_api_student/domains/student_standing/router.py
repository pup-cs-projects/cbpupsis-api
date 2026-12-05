"""Student HTTP routes for stored academic standing and standing appeals."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_api_student.domains.student_standing import service
from cbpupsis_api_student.domains.student_standing.schemas import (
    CreateStandingAppealRequest,
    StandingAppealRead,
    StandingRead,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.academic_standing.constants import (
    CREATE_STANDING_APPEAL,
    READ_ACADEMIC_STANDING,
    READ_STANDING_APPEAL,
)
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission

router = APIRouter()


@router.get(
    "/standing",
    response_model=StandingRead,
    operation_id="get_student_academic_standing",
    responses={
        401: {"description": "A live student bearer session is required."},
        403: {"description": "ReadAcademicStanding permission is required."},
        404: {
            "description": "RESOURCE_NOT_FOUND when probing another student's standing."
        },
    },
)
async def get_standing(
    student_id: uuid.UUID | None = Query(default=None, alias="studentId"),
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(READ_ACADEMIC_STANDING)),
    db: AsyncSession = Depends(get_db),
) -> StandingRead:
    """Return the signed-in student's stored academic standing without recomputing."""
    return await service.get_standing(
        db, student_id=user.id, target_student_id=student_id
    )


@router.post(
    "/standing-appeals",
    response_model=StandingAppealRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_student_standing_appeal",
    responses={
        401: {"description": "A live student bearer session is required."},
        403: {"description": "CreateStandingAppeal permission is required."},
        404: {"description": "RESOURCE_NOT_FOUND when term does not exist."},
        409: {
            "description": "ACAD_APPEAL_NOT_ALLOWED for Good Standing or "
            "Warning Level 1, or "
            "ACAD_APPEAL_ALREADY_OPEN when an open appeal already exists for the term."
        },
    },
)
async def create_standing_appeal(
    body: CreateStandingAppealRequest,
    request: Request,
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(CREATE_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> StandingAppealRead:
    """File an appeal against a non-Good Standing evaluation."""
    return await service.file_appeal(
        db,
        student_id=user.id,
        payload=body,
        client_ip=client_ip_or_none(request),
    )


@router.get(
    "/standing-appeals",
    response_model=list[StandingAppealRead],
    operation_id="list_student_standing_appeals",
    responses={
        401: {"description": "A live student bearer session is required."},
        403: {"description": "ReadStandingAppeal permission is required."},
    },
)
async def list_standing_appeals(
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(READ_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> list[StandingAppealRead]:
    """List the signed-in student's standing appeals, newest first."""
    return await service.list_appeals(db, student_id=user.id)


@router.get(
    "/standing-appeals/{appealId}",
    response_model=StandingAppealRead,
    operation_id="get_student_standing_appeal",
    responses={
        401: {"description": "A live student bearer session is required."},
        403: {"description": "ReadStandingAppeal permission is required."},
        404: {
            "description": (
                "RESOURCE_NOT_FOUND when missing or owned by another student."
            )
        },
    },
)
async def get_standing_appeal(
    appealId: uuid.UUID,
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(READ_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> StandingAppealRead:
    """Return one standing appeal owned by the signed-in student."""
    return await service.get_appeal(db, student_id=user.id, appeal_id=appealId)
