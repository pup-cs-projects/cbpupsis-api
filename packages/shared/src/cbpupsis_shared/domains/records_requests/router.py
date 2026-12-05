"""HTTP routers for student, admin, and public verification records endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.middleware.rate_limit import client_ip, client_ip_or_none, limiter
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.constants import ROLE_STUDENT
from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user
from cbpupsis_shared.domains.auth.exceptions import ResourceNotFoundError
from cbpupsis_shared.domains.iam.dependencies import require_permission
from cbpupsis_shared.domains.records_requests import service
from cbpupsis_shared.domains.records_requests.constants import CREATE_RECORDS_REQUEST
from cbpupsis_shared.domains.records_requests.schemas import (
    AdminRecordsRequestRead,
    RecordsRequestCreate,
    RecordsRequestDecision,
    RecordsRequestRead,
    RecordsVerificationRead,
)


async def _private_response(request: Request) -> None:
    request.state.private_response = True
    request.state.redact_validation_errors = True
    request.state.safe_error_metadata = True


async def _student_record_user(
    user: CurrentUser = Depends(get_current_user),
) -> CurrentUser:
    if user.role != ROLE_STUDENT:
        raise ResourceNotFoundError
    return user


Database = Annotated[AsyncSession, Depends(get_db)]
Student = Annotated[CurrentUser, Depends(_student_record_user)]
_student_permission = [Depends(require_permission(CREATE_RECORDS_REQUEST))]

student_router = APIRouter(
    dependencies=[Depends(_private_response), Depends(_student_record_user)],
    responses={
        401: {"description": "A live authenticated student session is required."},
        403: {"description": "CreateRecordsRequest permission is required."},
        404: {
            "description": (
                "RESOURCE_NOT_FOUND when missing or outside caller ownership."
            )
        },
    },
)


@student_router.post(
    "",
    response_model=RecordsRequestRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_student_records_request",
    dependencies=_student_permission,
)
async def create_student_records_request(
    body: RecordsRequestCreate,
    student: Student,
    db: Database,
) -> RecordsRequestRead:
    """File a transcript or honorable dismissal request (AC-FORM-005.1)."""
    return await service.create_request(
        db,
        student_id=student.id,
        request_type=body.type,
        purpose=body.purpose,
    )


@student_router.get(
    "",
    response_model=list[RecordsRequestRead],
    operation_id="list_student_records_requests",
    dependencies=_student_permission,
)
async def list_student_records_requests(
    student: Student,
    db: Database,
) -> list[RecordsRequestRead]:
    """List records requests filed by the authenticated student."""
    return await service.list_student_requests(db, student_id=student.id)


@student_router.get(
    "/{requestId}",
    response_model=RecordsRequestRead,
    operation_id="get_student_records_request",
    dependencies=_student_permission,
)
async def get_student_records_request(
    requestId: uuid.UUID,
    student: Student,
    db: Database,
) -> RecordsRequestRead:
    """Read one records request owned by the authenticated student."""
    return await service.get_student_request(
        db, student_id=student.id, request_id=requestId
    )


@student_router.get(
    "/{requestId}/document",
    response_class=Response,
    operation_id="download_student_records_document",
    dependencies=_student_permission,
    responses={
        200: {
            "description": "Issued official PDF document.",
            "content": {"application/pdf": {}},
        },
        409: {"description": "RECORDS_DOCUMENT_NOT_ISSUED if not yet issued."},
    },
)
async def download_student_records_document(
    requestId: uuid.UUID,
    student: Student,
    db: Database,
) -> Response:
    """Download the issued transcript or honorable dismissal PDF (owner only)."""
    content, filename = await service.get_student_document(
        db, student_id=student.id, request_id=requestId
    )
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


public_router = APIRouter(dependencies=[Depends(_private_response)])


@public_router.get(
    "/verify/{code}",
    response_model=RecordsVerificationRead,
    operation_id="verify_public_record",
    responses={
        404: {
            "description": "RESOURCE_NOT_FOUND: unknown or invalid verification code."
        },
        429: {"description": "rate_limited: too many verification checks per IP."},
    },
)
@limiter.shared_limit("10/minute", scope="records.verify", key_func=client_ip)
async def verify_public_record(
    request: Request,
    code: str,
    db: Database,
) -> RecordsVerificationRead:
    """Verify an issued transcript or honorable dismissal without authentication."""
    return await service.verify_record(db, code=code)


def build_admin_router(read_guard: Any, issue_guard: Any) -> APIRouter:
    """Build the admin records requests router guarded by app-owned Admin guards."""
    admin_router = APIRouter(dependencies=[Depends(_private_response)])

    @admin_router.get(
        "",
        response_model=list[AdminRecordsRequestRead],
        operation_id="list_admin_records_requests",
        responses={
            401: {"description": "An MFA-completed Admin session is required."},
            403: {
                "description": "AUTH_INSUFFICIENT_ROLE when lacking ReadRecordsRequest."
            },
        },
    )
    async def list_admin_records_requests(
        admin: Any = Depends(read_guard),
        db: AsyncSession = Depends(get_db),
    ) -> list[AdminRecordsRequestRead]:
        """List records requests filtered by the caller's Admin data scope."""
        return await service.list_admin_requests(
            db,
            position=admin.position,
            department_id=admin.department_id,
            college_id=admin.college_id,
        )

    @admin_router.patch(
        "/{requestId}",
        response_model=AdminRecordsRequestRead,
        operation_id="decide_admin_records_request",
        responses={
            401: {"description": "An MFA-completed Admin session is required."},
            403: {"description": "AUTH_INSUFFICIENT_ROLE when lacking IssueRecords."},
            404: {"description": "RESOURCE_NOT_FOUND when missing or outside scope."},
            409: {
                "description": (
                    "RECORDS_CLEARANCE_INCOMPLETE (with details.holds[]) or "
                    "REQUEST_ALREADY_DECIDED."
                )
            },
            422: {
                "description": (
                    "DECISION_REMARKS_REQUIRED when rejecting without remarks."
                )
            },
        },
    )
    async def decide_admin_records_request(
        requestId: uuid.UUID,
        body: RecordsRequestDecision,
        request: Request,
        admin: Any = Depends(issue_guard),
        db: AsyncSession = Depends(get_db),
    ) -> AdminRecordsRequestRead:
        """Issue (when cleared) or reject a records request (Registrar only)."""
        return await service.decide_request(
            db,
            request_id=requestId,
            decision=body.decision,
            remarks=body.remarks,
            reviewer_id=admin.id,
            position=admin.position,
            client_ip=client_ip_or_none(request),
        )

    return admin_router


#: Satisfies domain-layer export conventions while apps mount specific routers.
router = student_router
