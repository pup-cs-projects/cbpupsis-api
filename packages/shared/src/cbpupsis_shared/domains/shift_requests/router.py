"""HTTP router builders for student and admin shift request endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.shift_requests import service
from cbpupsis_shared.domains.shift_requests.schemas import (
    ShiftRequestCreate,
    ShiftRequestDecision,
    ShiftRequestRead,
    ShiftTargetProgramRead,
)


def build_student_router(student_guard) -> APIRouter:
    """Build student-facing shift request routes."""
    student_router = APIRouter()

    @student_router.post(
        "",
        status_code=status.HTTP_201_CREATED,
        response_model=ShiftRequestRead,
        operation_id="create_student_shift_request",
        responses={
            401: {"description": "A live student bearer session is required."},
            403: {"description": "CreateShiftRequest permission is required."},
            404: {
                "description": "RESOURCE_NOT_FOUND when the target program is unknown."
            },
            409: {
                "description": (
                    "SHIFT_HOLD_OPEN (with details.holds) or "
                    "SHIFT_REQUEST_ALREADY_OPEN."
                )
            },
        },
    )
    async def create_shift_request(
        body: ShiftRequestCreate,
        request: Request,
        user=Depends(student_guard),
        db: AsyncSession = Depends(get_db),
    ) -> ShiftRequestRead:
        """File a new shift request in PENDING_RELEASE."""
        return await service.file_shift_request(
            db,
            student_id=user.id,
            payload=body,
            client_ip=client_ip_or_none(request),
        )

    @student_router.get(
        "",
        response_model=list[ShiftRequestRead],
        operation_id="list_student_shift_requests",
        responses={
            401: {"description": "A live student bearer session is required."},
            403: {"description": "CreateShiftRequest permission is required."},
        },
    )
    async def list_own_shift_requests(
        user=Depends(student_guard),
        db: AsyncSession = Depends(get_db),
    ) -> list[ShiftRequestRead]:
        """List shift requests filed by the signed-in student."""
        return await service.list_student_shift_requests(db, student_id=user.id)

    # Declared before "/{request_id}" so "programs" is not read as an id.
    @student_router.get(
        "/programs",
        response_model=list[ShiftTargetProgramRead],
        operation_id="list_student_shift_target_programs",
        responses={
            401: {"description": "A live student bearer session is required."},
            403: {"description": "CreateShiftRequest permission is required."},
        },
    )
    async def list_shift_target_programs(
        user=Depends(student_guard),
        db: AsyncSession = Depends(get_db),
    ) -> list[ShiftTargetProgramRead]:
        """List active programs, other than the student's own, open as targets."""
        return await service.list_shift_target_programs(db, student_id=user.id)

    @student_router.get(
        "/{request_id}",
        response_model=ShiftRequestRead,
        operation_id="get_student_shift_request",
        responses={
            401: {"description": "A live student bearer session is required."},
            403: {"description": "CreateShiftRequest permission is required."},
            404: {
                "description": (
                    "RESOURCE_NOT_FOUND when the request does not exist or belongs "
                    "to another student."
                )
            },
        },
    )
    async def get_own_shift_request(
        request_id: uuid.UUID,
        user=Depends(student_guard),
        db: AsyncSession = Depends(get_db),
    ) -> ShiftRequestRead:
        """Read one shift request owned by the signed-in student."""
        return await service.get_student_shift_request(
            db, student_id=user.id, request_id=request_id
        )

    return student_router


def build_admin_router(read_guard, decide_guard) -> APIRouter:
    """Build admin-facing shift request routes shared by Dean, Chair, and Registrar."""
    admin_router = APIRouter()

    @admin_router.get(
        "",
        response_model=list[ShiftRequestRead],
        operation_id="list_admin_shift_requests",
        responses={
            401: {"description": "A live MFA-verified Admin session is required."},
            403: {
                "description": (
                    "AUTH_INSUFFICIENT_ROLE when ReadShiftRequest is missing."
                )
            },
        },
    )
    async def list_shift_requests(
        admin=Depends(read_guard),
        db: AsyncSession = Depends(get_db),
    ) -> list[ShiftRequestRead]:
        """List shift requests within the caller's role and department/college scope."""
        return await service.list_admin_shift_requests(
            db,
            position=admin.position,
            department_id=admin.department_id,
            college_id=admin.college_id,
        )

    @admin_router.patch(
        "/{request_id}",
        response_model=ShiftRequestRead,
        operation_id="decide_admin_shift_request",
        responses={
            401: {"description": "A live MFA-verified Admin session is required."},
            403: {
                "description": (
                    "AUTH_INSUFFICIENT_ROLE when DecideShiftRequest is missing or "
                    "the caller's role cannot perform that decision."
                )
            },
            404: {
                "description": (
                    "RESOURCE_NOT_FOUND when missing or outside the Dean's college "
                    "scope."
                )
            },
            409: {
                "description": (
                    "APPROVAL_OUT_OF_ORDER, REQUEST_ALREADY_DECIDED, or "
                    "SHIFT_TARGET_CURRICULUM_MISSING when applying to a program "
                    "with no active curriculum."
                )
            },
            422: {
                "description": (
                    "DECISION_REMARKS_REQUIRED when rejecting without remarks."
                )
            },
        },
    )
    async def decide_shift_request(
        request_id: uuid.UUID,
        body: ShiftRequestDecision,
        request: Request,
        admin=Depends(decide_guard),
        db: AsyncSession = Depends(get_db),
    ) -> ShiftRequestRead:
        """Record a RELEASE, ACCEPT, APPLY, or REJECT decision on a shift request."""
        return await service.decide_shift_request(
            db,
            request_id=request_id,
            actor_id=admin.id,
            position=admin.position,
            department_id=admin.department_id,
            college_id=admin.college_id,
            payload=body,
            client_ip=client_ip_or_none(request),
        )

    return admin_router
