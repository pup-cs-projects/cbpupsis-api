"""Faculty HTTP routes to list and decide grade appeals on their sections."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_faculty.domains.faculty_auth.dependencies import (
    require_faculty_session,
)
from cbpupsis_api_faculty.domains.faculty_grade_appeals import service
from cbpupsis_api_faculty.domains.faculty_grade_appeals.schemas import (
    GradeAppealDecision,
    GradeAppealDecisionRead,
    GradeAppealPage,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.grade_appeals.constants import DECIDE_GRADE_APPEAL
from cbpupsis_shared.domains.iam.dependencies import require_permission


def private_appeal_request(request: Request) -> None:
    request.state.private_response = True
    request.state.redact_validation_errors = True
    request.state.safe_error_metadata = True


router = APIRouter(
    dependencies=[
        Depends(private_appeal_request),
        Depends(require_faculty_session),
        Depends(require_permission(DECIDE_GRADE_APPEAL)),
    ],
    responses={
        401: {"description": "AUTH_SESSION_EXPIRED or AUTH_MFA_REQUIRED."},
        403: {"description": "AUTH_INSUFFICIENT_ROLE or missing DecideGradeAppeal."},
    },
)


@router.get(
    "/grade-appeals",
    response_model=GradeAppealPage,
    operation_id="list_faculty_grade_appeals",
)
async def list_grade_appeals(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealPage:
    """List appeals on sections the caller is the faculty of record for."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.list_faculty_appeals(
        db, faculty_id=user.id, limit=limit, offset=offset
    )


@router.get(
    "/grade-appeals/{appealId}/evidence",
    response_class=Response,
    operation_id="download_faculty_grade_appeal_evidence",
    responses={
        200: {
            "description": "The evidence file the student uploaded.",
            "content": {
                "application/pdf": {},
                "image/jpeg": {},
                "image/png": {},
            },
        },
        404: {
            "description": "RESOURCE_NOT_FOUND: missing, or on a section the caller "
            "does not teach."
        },
    },
)
async def download_grade_appeal_evidence(
    appealId: uuid.UUID,
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Download the evidence of an appeal the caller can already read."""
    evidence = await service.get_faculty_appeal_evidence(
        db, faculty_id=user.id, appeal_id=appealId
    )
    return Response(
        content=evidence.content,
        media_type=evidence.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{evidence.filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch(
    "/grade-appeals/{appealId}",
    response_model=GradeAppealDecisionRead,
    operation_id="decide_faculty_grade_appeal",
    responses={
        404: {
            "description": "RESOURCE_NOT_FOUND: missing, or on a section the caller "
            "does not teach."
        },
        409: {"description": "REQUEST_ALREADY_DECIDED: decided or already escalated."},
        422: {"description": "DECISION_REMARKS_REQUIRED: rejection without remarks."},
    },
)
async def decide_grade_appeal(
    appealId: uuid.UUID,
    decision: GradeAppealDecision,
    request: Request,
    response: Response,
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealDecisionRead:
    """Approve or reject a Pending Faculty appeal. Approval never changes the mark."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.decide_faculty_appeal(
        db,
        faculty_id=user.id,
        appeal_id=appealId,
        decision=decision,
        client_ip=client_ip_or_none(request),
    )
