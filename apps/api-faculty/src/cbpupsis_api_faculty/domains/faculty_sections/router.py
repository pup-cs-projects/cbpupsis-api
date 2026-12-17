"""HTTP routing for faculty sections, mounted at /api/v1/faculty/sections.

Both checks on every endpoint: the coarse ``ReadCourseSection`` permission plus
an MFA-completed faculty session here, and the ownership check in the service.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_faculty.domains.faculty_auth.dependencies import (
    require_faculty_session,
)
from cbpupsis_api_faculty.domains.faculty_sections import service
from cbpupsis_api_faculty.domains.faculty_sections.schemas import (
    CourseSectionRosterRead,
    EnrollmentStatus,
    FacultySectionListItem,
    FacultyStudentRead,
    FacultyStudentRecordRead,
    GradeStatus,
    SectionEvaluationResult,
)
from cbpupsis_core.pagination import Page
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission
from cbpupsis_shared.domains.sections.constants import READ_COURSE_SECTION

router = APIRouter(
    dependencies=[
        Depends(require_faculty_session),
        Depends(require_permission(READ_COURSE_SECTION)),
    ]
)


@router.get(
    "",
    response_model=Page[FacultySectionListItem],
    responses={404: {"description": "RESOURCE_NOT_FOUND for an unknown termId."}},
)
async def list_sections(
    term_id: uuid.UUID | None = Query(default=None, alias="termId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> Page[FacultySectionListItem]:
    """List the sections assigned to you for one term (US-FAC-006).

    Without `termId` the current term is used. Each row carries the course,
    weekly meetings, capacity, and `enrolledCount` (enrolled students only).
    """
    return await service.list_own_sections(
        db, faculty_id=user.id, limit=limit, offset=offset, term_id=term_id
    )


@router.get("/{section_id}/roster", response_model=CourseSectionRosterRead)
async def section_roster(
    section_id: uuid.UUID,
    enrollment_status: EnrollmentStatus | None = Query(
        default=None, alias="enrollmentStatus"
    ),
    grade_status: GradeStatus | None = Query(default=None, alias="gradeStatus"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> CourseSectionRosterRead:
    """Return one of your sections with its roster; 404 for anyone else's."""
    return await service.get_section_roster(
        db,
        faculty_id=user.id,
        section_id=section_id,
        enrollment_status=enrollment_status,
        grade_status=grade_status,
        limit=limit,
        offset=offset,
    )


@router.get("/{section_id}/roster/export", response_class=Response)
async def export_section_roster(
    section_id: uuid.UUID,
    format: Literal["csv"] = Query(default="csv"),
    enrollment_status: EnrollmentStatus | None = Query(
        default=None, alias="enrollmentStatus"
    ),
    grade_status: GradeStatus | None = Query(default=None, alias="gradeStatus"),
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export every student matching the same roster filters."""
    content = await service.export_section_roster_csv(
        db,
        faculty_id=user.id,
        section_id=section_id,
        enrollment_status=enrollment_status,
        grade_status=grade_status,
    )
    return Response(
        content=content,
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="section-{section_id}-roster.csv"'
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{section_id}/roster/{student_id}", response_model=FacultyStudentRead)
async def section_student(
    section_id: uuid.UUID,
    student_id: uuid.UUID,
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> FacultyStudentRead:
    """Return the teaching-safe details of one student in the section."""
    return await service.get_section_student(
        db,
        faculty_id=user.id,
        section_id=section_id,
        student_id=student_id,
    )


@router.get(
    "/{section_id}/roster/{student_id}/record",
    response_model=FacultyStudentRecordRead,
)
async def section_student_record(
    section_id: uuid.UUID,
    student_id: uuid.UUID,
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> FacultyStudentRecordRead:
    """Disclose course-scoped results and write the required audit row."""
    return await service.get_section_student_record(
        db,
        faculty_id=user.id,
        section_id=section_id,
        student_id=student_id,
    )


@router.get(
    "/{section_id}/evaluation-results",
    response_model=SectionEvaluationResult,
    operation_id="get_faculty_section_evaluation_results",
    responses={
        404: {"description": "RESOURCE_NOT_FOUND for a section not assigned to you."}
    },
)
async def section_evaluation_results(
    section_id: uuid.UUID,
    response: Response,
    user: CurrentUser = Depends(require_faculty_session),
    db: AsyncSession = Depends(get_db),
) -> SectionEvaluationResult:
    """Anonymous evaluation results for one of your sections (US-FORM-001).

    Totals per question and a shuffled comment list, never a student id. Below
    `minimumResponses` answers, `insufficientResponses` is true and no ratings
    or comments are returned.
    """
    response.headers["Cache-Control"] = "private, no-store"
    return await service.faculty_section_results(
        db, faculty_id=user.id, section_id=section_id
    )
