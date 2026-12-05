"""Admin HTTP routes for role-scoped academic standing appeal review."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_auth.dependencies import (
    AdminSession,
    require_admin_session,
)
from cbpupsis_api_admin.domains.standing_appeals import service
from cbpupsis_api_admin.domains.standing_appeals.schemas import (
    DecideStandingAppealRequest,
    StandingAppealRead,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.academic_standing.constants import (
    DECIDE_STANDING_APPEAL,
    READ_STANDING_APPEAL,
)
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission

router = APIRouter()


@router.get(
    "",
    response_model=list[StandingAppealRead],
    operation_id="list_admin_standing_appeals",
    responses={
        401: {"description": "An admin session is required."},
        403: {"description": "ReadStandingAppeal permission is required."},
    },
)
async def list_standing_appeals(
    admin: AdminSession = Depends(require_admin_session),
    _authorized: CurrentUser = Depends(require_permission(READ_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> list[StandingAppealRead]:
    """List standing appeals scoped to Chair dept, Dean college, or all (Registrar)."""
    return await service.list_appeals(
        db,
        position=admin.position,
        department_id=admin.department_id,
        college_id=admin.college_id,
    )


@router.get(
    "/{appealId}",
    response_model=StandingAppealRead,
    operation_id="get_admin_standing_appeal",
    responses={
        401: {"description": "An admin session is required."},
        403: {"description": "ReadStandingAppeal permission is required."},
        404: {
            "description": "RESOURCE_NOT_FOUND when missing or outside caller scope."
        },
    },
)
async def get_standing_appeal(
    appealId: uuid.UUID,
    admin: AdminSession = Depends(require_admin_session),
    _authorized: CurrentUser = Depends(require_permission(READ_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> StandingAppealRead:
    """Read one in-scope standing appeal (anti-probing 404 outside scope)."""
    return await service.get_appeal(
        db,
        appeal_id=appealId,
        position=admin.position,
        department_id=admin.department_id,
        college_id=admin.college_id,
    )


@router.patch(
    "/{appealId}",
    response_model=StandingAppealRead,
    operation_id="decide_admin_standing_appeal",
    responses={
        401: {"description": "An admin session is required."},
        403: {
            "description": "DecideStandingAppeal permission (College Dean) required."
        },
        404: {
            "description": "RESOURCE_NOT_FOUND when missing or outside Dean's college."
        },
        409: {"description": "REQUEST_ALREADY_DECIDED when already decided."},
        422: {"description": "DECISION_REMARKS_REQUIRED when remarks are empty."},
    },
)
async def decide_standing_appeal(
    appealId: uuid.UUID,
    body: DecideStandingAppealRequest,
    request: Request,
    admin: AdminSession = Depends(require_admin_session),
    _authorized: CurrentUser = Depends(require_permission(DECIDE_STANDING_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> StandingAppealRead:
    """Grant or deny an in-scope standing appeal as a College Dean."""
    return await service.decide_appeal(
        db,
        appeal_id=appealId,
        decision=body.decision,
        remarks=body.remarks,
        reviewer_id=admin.id,
        position=admin.position,
        department_id=admin.department_id,
        college_id=admin.college_id,
        client_ip=client_ip_or_none(request),
    )
