"""Evaluation results for the shared admin page (US-FORM-001).

``ReadAllFacultyEvaluation`` is held by Chair and Dean only, so Registrar and
Finance answer 403. The service scopes rows: a Chair sees their department's
sections, a Dean their college's, and a section outside that is 404.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_auth.dependencies import (
    AdminSession,
    require_admin_permission,
)
from cbpupsis_api_admin.domains.evaluation_results import service
from cbpupsis_api_admin.domains.evaluation_results.schemas import (
    EvaluationResultPage,
)
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.evaluations.constants import (
    READ_ALL_FACULTY_EVALUATION,
)

_reader = require_admin_permission(READ_ALL_FACULTY_EVALUATION)


def private_results_request(request: Request) -> None:
    request.state.private_response = True


router = APIRouter(
    dependencies=[Depends(private_results_request)],
    responses={
        401: {"description": "AUTH_SESSION_EXPIRED or AUTH_MFA_REQUIRED."},
        403: {"description": "Missing ReadAllFacultyEvaluation (Registrar, Finance)."},
        404: {"description": "RESOURCE_NOT_FOUND for a section outside your scope."},
    },
)


@router.get(
    "",
    response_model=EvaluationResultPage,
    operation_id="list_admin_evaluation_results",
)
async def list_evaluation_results(
    response: Response,
    section_id: uuid.UUID | None = Query(default=None, alias="sectionId"),
    academic_term_id: uuid.UUID | None = Query(default=None, alias="termId"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    admin: AdminSession = Depends(_reader),
    db: AsyncSession = Depends(get_db),
) -> EvaluationResultPage:
    """Anonymous results for sections in your scope.

    `sectionId` narrows to one section (404 when outside your scope). Otherwise
    one term's sections are listed: `termId`, else the term of the current
    evaluation period, else the current term. Each item has totals per question
    and shuffled comments, or `insufficientResponses: true` and neither.
    """
    response.headers["Cache-Control"] = "private, no-store"
    return await service.admin_results(
        db,
        position=admin.position,
        department_id=admin.department_id,
        college_id=admin.college_id,
        academic_term_id=academic_term_id,
        section_id=section_id,
        limit=limit,
        offset=offset,
    )
