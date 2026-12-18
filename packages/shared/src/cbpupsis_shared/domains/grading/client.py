"""Internal client for the grading domain: the extraction swap point."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.grading import service
from cbpupsis_shared.domains.grading.corrections import (
    decide_correction,
    file_correction,
    list_corrections,
    read_correction,
)
from cbpupsis_shared.domains.grading.schemas import (
    CreateIncompleteCompletionRequest,
    FinalizeGradesRead,
    FinalizeGradesRequest,
    GradeDeadlineRead,
    IncExpiryRunResult,
    IncompleteCompletionDecisionRequest,
    IncompleteCompletionRead,
    IncompleteGradeRead,
    IncReminderRunResult,
    PostedGradeRead,
    SaveGradeDraftRequest,
    ScholasticStandingRead,
    SectionGradesRead,
    SectionRosterGrade,
)
from cbpupsis_shared.domains.grading.service import (
    academic_record as academic_record,
)
from cbpupsis_shared.domains.grading.service import (
    decide_incomplete_completion,
    expire_overdue_incompletes,
    file_incomplete_completion,
    finalize_section_grades,
    get_section_grade_deadline,
    get_section_grades,
    list_admin_incomplete_completions,
    list_faculty_incompletes,
    list_published_marks_for_enrollments,
    list_section_incompletes,
    posted_grade_for,
    read_grades,
    read_transcript,
    remind_pending_incompletes,
    save_section_grade_draft,
    sync_term_standings,
)

__all__ = [
    "CreateIncompleteCompletionRequest",
    "FinalizeGradesRead",
    "FinalizeGradesRequest",
    "GradeDeadlineRead",
    "IncExpiryRunResult",
    "IncReminderRunResult",
    "IncompleteCompletionDecisionRequest",
    "IncompleteCompletionRead",
    "IncompleteGradeRead",
    "PostedGradeRead",
    "SaveGradeDraftRequest",
    "ScholasticStandingRead",
    "SectionGradesRead",
    "SectionRosterGrade",
    "decide_correction",
    "decide_incomplete_completion",
    "expire_overdue_incompletes",
    "file_correction",
    "file_incomplete_completion",
    "finalize_section_grades",
    "get_previous_regular_term_gwa",
    "get_section_grade_deadline",
    "get_section_grades",
    "get_student_scholastic_standing",
    "grade_distribution_counts",
    "list_admin_incomplete_completions",
    "list_corrections",
    "list_faculty_incompletes",
    "list_published_marks_for_enrollments",
    "list_section_incompletes",
    "posted_grade_for",
    "read_correction",
    "read_grades",
    "read_transcript",
    "remind_pending_incompletes",
    "save_section_grade_draft",
    "section_roster_grades",
    "sections_have_marks",
    "sync_term_standings",
]


async def sections_have_marks(
    db: AsyncSession, section_ids: Collection[uuid.UUID]
) -> bool:
    return await service.sections_have_marks(db, section_ids)


async def section_roster_grades(
    db: AsyncSession, enrollment_ids: set[uuid.UUID]
) -> dict[uuid.UUID, SectionRosterGrade]:
    return await service.section_roster_grades(db, enrollment_ids)


async def get_previous_regular_term_gwa(
    db: AsyncSession, *, student_id: uuid.UUID, before: date
) -> Decimal | None:
    return await service.get_previous_regular_term_gwa(
        db, student_id=student_id, before=before
    )


async def get_student_scholastic_standing(
    db: AsyncSession, student_id: uuid.UUID
) -> ScholasticStandingRead:
    return await service.get_student_scholastic_standing(db, student_id)


async def grade_distribution_counts(
    db: AsyncSession,
    *,
    term_id: uuid.UUID,
    course_id: uuid.UUID,
    department: str | None = None,
    college: str | None = None,
) -> list[tuple[uuid.UUID, str, str, int]]:
    return await service.grade_distribution_counts(
        db,
        term_id=term_id,
        course_id=course_id,
        department=department,
        college=college,
    )
