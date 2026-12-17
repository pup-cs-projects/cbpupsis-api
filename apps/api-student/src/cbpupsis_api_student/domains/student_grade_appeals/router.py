"""Student HTTP routes to file a grade appeal and read it back."""

from __future__ import annotations

import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_api_student.domains.student_grade_appeals import service
from cbpupsis_api_student.domains.student_grade_appeals.schemas import (
    GradeAppealRead,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.grade_appeals.constants import (
    CREATE_GRADE_APPEAL,
    MAX_EVIDENCE_BYTES,
)
from cbpupsis_shared.domains.iam.dependencies import require_permission


def private_appeal_request(request: Request) -> None:
    request.state.private_response = True
    request.state.safe_error_metadata = True


router = APIRouter(
    dependencies=[Depends(private_appeal_request)],
    responses={
        401: {"description": "A live student bearer session is required."},
        403: {"description": "CreateGradeAppeal permission is required."},
        404: {
            "description": "RESOURCE_NOT_FOUND: no posted grade of the caller's, "
            "or another student's appeal."
        },
    },
)


@router.post(
    "/grade-appeals",
    response_model=GradeAppealRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_student_grade_appeal",
    responses={
        409: {
            "description": "GRADE_APPEAL_ALREADY_OPEN with appealId of the open appeal."
        },
        413: {"description": "FILE_TOO_LARGE: the file is over 5 MB."},
        415: {
            "description": "UNSUPPORTED_MEDIA_TYPE: the content is not a PDF, JPEG, "
            "or PNG (the file name and declared type are ignored)."
        },
        422: {"description": "VALIDATION_ERROR: empty reason (field: reason)."},
    },
)
async def create_grade_appeal(
    request: Request,
    response: Response,
    section_id: uuid.UUID = Form(..., alias="sectionId"),
    reason: str = Form(""),
    file: UploadFile = File(...),
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(CREATE_GRADE_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealRead:
    """File an appeal on the caller's own posted grade, with one evidence file."""
    response.headers["Cache-Control"] = "private, no-store"
    try:
        content = await file.read(MAX_EVIDENCE_BYTES + 1)
        return await service.file_appeal(
            db,
            student_id=user.id,
            section_id=section_id,
            reason=reason,
            content=content,
            client_ip=client_ip_or_none(request),
        )
    finally:
        await file.close()


@router.get(
    "/grade-appeals/{appealId}",
    response_model=GradeAppealRead,
    operation_id="get_student_grade_appeal",
)
async def get_grade_appeal(
    appealId: uuid.UUID,
    response: Response,
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(CREATE_GRADE_APPEAL)),
    db: AsyncSession = Depends(get_db),
) -> GradeAppealRead:
    """Read one of the caller's own grade appeals."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.get_student_appeal(db, student_id=user.id, appeal_id=appealId)
