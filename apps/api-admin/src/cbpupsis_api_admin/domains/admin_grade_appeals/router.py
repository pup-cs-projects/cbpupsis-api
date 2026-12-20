"""One admin endpoint family for escalated grade appeals.

Chair, Dean, and Registrar share the page; the position sets the data scope.
Only the Chair holds DecideEscalatedGradeAppeal, so a Dean or Registrar PATCH
answers 403 AUTH_INSUFFICIENT_ROLE before any record is read.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_auth.dependencies import (
    AdminSession,
    require_admin_permission,
)
from cbpupsis_api_admin.domains.admin_grade_appeals import service
from cbpupsis_api_admin.domains.admin_grade_appeals.schemas import (
    GradeAppealDecision,
    GradeAppealDecisionRead,
    GradeAppealPage,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.grade_appeals.constants import (
    DECIDE_ESCALATED_GRADE_APPEAL,
    READ_GRADE_APPEAL,
)

_reader = require_admin_permission(READ_GRADE_APPEAL)
_decider = require_admin_permission(DECIDE_ESCALATED_GRADE_APPEAL)


def private_appeal_request(request: Request) -> None:
    request.state.private_response = True
    request.state.redact_validation_errors = True
    request.state.safe_error_metadata = True


router = APIRouter(
    dependencies=[Depends(private_appeal_request)],
    responses={
        401: {"description": "AUTH_SESSION_EXPIRED or AUTH_MFA_REQUIRED."},
        403: {"description": "AUTH_INSUFFICIENT_ROLE: the position lacks access."},
    },
)


def _scope(admin: AdminSession) -> dict[str, str | None]:
    return {
        "position": admin.position,
        "department": admin.department_id,
        "college": admin.college_id,
    }


@router.get("", response_model=GradeAppealPage, operation_id="list_admin_grade_appeals")
async def list_grade_appeals(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: AdminSession = Depends(_reader),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealPage:
    """Escalated appeals: Chair own department, Dean own college, Registrar all."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.list_admin_appeals(
        db, **_scope(admin), limit=limit, offset=offset
    )


@router.get(
    "/{appealId}/evidence",
    response_class=Response,
    operation_id="download_admin_grade_appeal_evidence",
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
            "description": "RESOURCE_NOT_FOUND: missing, not escalated, or "
            "outside the caller's scope."
        },
    },
)
async def download_grade_appeal_evidence(
    appealId: uuid.UUID,
    admin: AdminSession = Depends(_reader),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Download the evidence of an appeal the caller can already read."""
    evidence = await service.get_admin_appeal_evidence(
        db, **_scope(admin), appeal_id=appealId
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
    "/{appealId}",
    response_model=GradeAppealDecisionRead,
    operation_id="decide_admin_grade_appeal",
    responses={
        404: {
            "description": "RESOURCE_NOT_FOUND: missing, not escalated, or outside "
            "the Chair's department."
        },
        409: {"description": "REQUEST_ALREADY_DECIDED."},
        422: {"description": "DECISION_REMARKS_REQUIRED: rejection without remarks."},
    },
)
async def decide_grade_appeal(
    appealId: uuid.UUID,
    decision: GradeAppealDecision,
    request: Request,
    response: Response,
    admin: AdminSession = Depends(_decider),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealDecisionRead:
    """The Department Chair decides a Pending Chair appeal in their department."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.decide_escalated_appeal(
        db,
        actor_id=admin.id,
        **_scope(admin),
        appeal_id=appealId,
        decision=decision,
        client_ip=client_ip_or_none(request),
    )
