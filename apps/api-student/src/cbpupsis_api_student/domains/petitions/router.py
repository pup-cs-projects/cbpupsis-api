"""The student's read-only petitions list. Files nothing (AC-FORM-003.7)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.petitions import service
from cbpupsis_api_student.domains.petitions.constants import (
    DEFAULT_LIMIT,
    READ_OWN_PETITION,
)
from cbpupsis_api_student.domains.petitions.schemas import PetitionPage
from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission


def private_petitions_request(request: Request) -> None:
    request.state.private_response = True


router = APIRouter(dependencies=[Depends(private_petitions_request)])


@router.get(
    "/petitions",
    response_model=PetitionPage,
    operation_id="list_student_petitions",
    responses={
        400: {
            "description": "INVALID_INPUT: unknown kind or status, or limit outside "
            "1 to 50. Returns field and, for kind and status, allowed."
        },
        401: {"description": "A live student bearer session is required."},
        403: {"description": "ReadOwnPetition permission is required."},
    },
)
async def list_petitions(
    response: Response,
    kind: str | None = Query(
        None,
        description="ADD_DROP, OVERLOAD, WAIVER, GRADE_APPEAL, or STANDING_APPEAL.",
    ),
    status: str | None = Query(
        None, description="SUBMITTED, PENDING_REVIEW, APPROVED, or REJECTED."
    ),
    limit: int = Query(DEFAULT_LIMIT, description="1 to 50."),
    offset: int = Query(0),
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(READ_OWN_PETITION)),
    db: AsyncSession = Depends(get_db),
) -> PetitionPage:
    """Every request the caller filed, from every form, newest first."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.list_petitions(
        db,
        student_id=user.id,
        kind=kind,
        status=status,
        limit=limit,
        offset=offset,
    )
