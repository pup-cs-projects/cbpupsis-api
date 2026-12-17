"""One source per kind of request: read it from the domain that owns it.

The petitions list owns no data. Each source calls the owning domain's client
for the caller's own requests and maps them onto :class:`PetitionItem`. To list
a new kind once its domain is on ``dev``, write one source here and add it to
``SOURCES``; the kind filter, ordering, and paging pick it up from there. A kind
whose domain is not on ``dev`` has no source, so it is left out, never faked.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.petitions.constants import (
    KIND_ADD_DROP,
    KIND_GRADE_APPEAL,
    KIND_OVERLOAD,
    KIND_STANDING_APPEAL,
    KIND_WAIVER,
    STATUS_APPROVED,
    STATUS_PENDING_REVIEW,
    STATUS_REJECTED,
)
from cbpupsis_api_student.domains.petitions.schemas import PetitionItem
from cbpupsis_shared.domains.academic_standing import client as academic_standing
from cbpupsis_shared.domains.academics import client as academics
from cbpupsis_shared.domains.enrollment import client as enrollment
from cbpupsis_shared.domains.grade_appeals import client as grade_appeals

Source = Callable[[AsyncSession, uuid.UUID], Awaitable[list[PetitionItem]]]


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _status(state: str) -> tuple[str, str | None]:
    """Map an owning domain's state onto (status, step)."""
    if state in {"APPROVED", "GRANTED"}:
        return STATUS_APPROVED, None
    if state in {"REJECTED", "DENIED"}:
        return STATUS_REJECTED, None
    if state.startswith("PENDING_") and state != "PENDING_REVIEW":
        return STATUS_PENDING_REVIEW, state
    return STATUS_PENDING_REVIEW, None


async def _term_labels(
    db: AsyncSession, term_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not term_ids:
        return {}
    return {
        term.id: f"{term.academic_year}-{term.semester}"
        for term in await academics.record_terms(db, set(term_ids))
    }


async def add_drop_requests(db: AsyncSession, student_id: uuid.UUID):
    rows = await enrollment.list_student_add_drop_requests(db, student_id=student_id)
    terms = await _term_labels(db, {row.academic_term_id for row in rows})
    items = []
    for row in rows:
        status, step = _status(row.state)
        courses = ", ".join(course.course_code for course in row.courses)
        term = terms.get(row.academic_term_id, "")
        subject = f"Add and drop, {term}" if term else "Add and drop"
        if courses:
            subject += f": {courses}"
        items.append(
            PetitionItem(
                id=row.request_id,
                kind=KIND_ADD_DROP,
                subject=subject,
                filed_at=_utc(row.created_at),
                status=status,
                step=step,
                decided_at=_utc(row.reviewed_at),
                remarks=row.remarks,
            )
        )
    return items


async def overload_requests(db: AsyncSession, student_id: uuid.UUID):
    rows = await enrollment.list_student_overload_requests(db, student_id=student_id)
    items = []
    for row in rows:
        status, step = _status(row.state)
        items.append(
            PetitionItem(
                id=row.overload_request_id,
                kind=KIND_OVERLOAD,
                subject=f"Overload of {row.requested_units} units, {row.term}",
                filed_at=_utc(row.created_at),
                status=status,
                step=step,
                decided_at=_utc(row.reviewed_at),
                remarks=row.remarks,
            )
        )
    return items


async def waiver_requests(db: AsyncSession, student_id: uuid.UUID):
    rows = await enrollment.list_student_waivers(db, student_id=student_id)
    items = []
    for row in rows:
        status, step = _status(row.state)
        items.append(
            PetitionItem(
                id=row.waiver_request_id,
                kind=KIND_WAIVER,
                subject=f"Prerequisite waiver: {row.prerequisite_course_code}",
                filed_at=_utc(row.created_at),
                status=status,
                step=step,
                decided_at=_utc(row.decided_at),
                remarks=row.review_remarks,
            )
        )
    return items


async def grade_appeal_requests(db: AsyncSession, student_id: uuid.UUID):
    rows = await grade_appeals.list_student_appeals(db, student_id=student_id)
    items = []
    for row in rows:
        status, step = _status(row.status)
        section = f"({row.section_name})" if row.section_name else None
        course = " ".join(part for part in (row.course_code, section) if part)
        items.append(
            PetitionItem(
                id=row.appeal_id,
                kind=KIND_GRADE_APPEAL,
                subject=f"Grade appeal: {course or 'course'}",
                filed_at=_utc(row.filed_at),
                status=status,
                step=step,
                decided_at=_utc(row.decided_at),
                remarks=row.remarks,
            )
        )
    return items


async def standing_appeal_requests(db: AsyncSession, student_id: uuid.UUID):
    rows = await academic_standing.list_student_appeals(db, student_id=student_id)
    items = []
    for row in rows:
        status, step = _status(row.state)
        items.append(
            PetitionItem(
                id=row.appeal_id,
                kind=KIND_STANDING_APPEAL,
                subject=f"Academic standing appeal, {row.term}",
                filed_at=_utc(row.created_at),
                status=status,
                # A College Dean decides every standing appeal (US-ACAD-001).
                step="PENDING_DEAN" if status == STATUS_PENDING_REVIEW else step,
                decided_at=_utc(row.resolved_at),
                remarks=row.remarks,
            )
        )
    return items


#: Every kind on ``dev``, in the order the filter lists them.
SOURCES: dict[str, Source] = {
    KIND_ADD_DROP: add_drop_requests,
    KIND_OVERLOAD: overload_requests,
    KIND_WAIVER: waiver_requests,
    KIND_GRADE_APPEAL: grade_appeal_requests,
    KIND_STANDING_APPEAL: standing_appeal_requests,
}
