"""HTTP routing for student faculty evaluations (US-FORM-001).

Both routes need a live student session and ``CreateFacultyEvaluation``. The
service checks enrollment, so a section the caller is not enrolled in is 404.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_api_student.domains.student_evaluations import service
from cbpupsis_api_student.domains.student_evaluations.schemas import (
    EvaluationSubmit,
    EvaluationSubmitted,
    StudentEvaluationList,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.evaluations.constants import CREATE_FACULTY_EVALUATION
from cbpupsis_shared.domains.iam.dependencies import require_permission


def private_evaluation_request(request: Request) -> None:
    # A validation error must never echo a submitted comment back into logs.
    request.state.private_response = True
    request.state.redact_validation_errors = True
    request.state.safe_error_metadata = True


router = APIRouter(
    dependencies=[
        Depends(private_evaluation_request),
        Depends(require_student_session),
        Depends(require_permission(CREATE_FACULTY_EVALUATION)),
    ],
    responses={
        401: {"description": "AUTH_SESSION_EXPIRED or AUTH_MFA_REQUIRED."},
        403: {"description": "Missing CreateFacultyEvaluation permission."},
    },
)


@router.get(
    "",
    response_model=StudentEvaluationList,
    operation_id="list_student_evaluations",
)
async def list_evaluations(
    response: Response,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> StudentEvaluationList:
    """List your enrolled sections for the evaluation period, each with its
    instructor and `evaluated` flag, plus the questions and the 1 to 5 scale."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.list_student_evaluations(db, student_id=user.id)


@router.post(
    "",
    response_model=EvaluationSubmitted,
    status_code=status.HTTP_201_CREATED,
    operation_id="submit_student_evaluation",
    responses={
        403: {
            "description": "EVALUATION_PERIOD_CLOSED with `opensAt` and `closesAt`, "
            "or a missing permission."
        },
        404: {"description": "RESOURCE_NOT_FOUND: not enrolled in the section."},
        409: {"description": "EVALUATION_ALREADY_SUBMITTED for this section."},
    },
)
async def submit_evaluation(
    data: EvaluationSubmit,
    response: Response,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> EvaluationSubmitted:
    """Submit one anonymous evaluation for a section you are enrolled in.

    The answers are stored without your id; only a separate "evaluated" mark
    names you, and it holds no answers.
    """
    response.headers["Cache-Control"] = "private, no-store"
    return await service.submit_evaluation(db, student_id=user.id, data=data)
