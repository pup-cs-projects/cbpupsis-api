"""Faculty evaluation rules (US-FORM-001).

Anonymity is a storage rule, not a display rule: a submission stages the
evaluated mark and the answers as two unrelated rows (AC-FORM-001.3). Results
are computed from the answers alone, so no result can carry a student id, and
below ``EVALUATION_MIN_RESPONSES`` answers nothing but the count is returned
(AC-FORM-001.8).
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_core.emails.layout import term_label
from cbpupsis_core.events import Event
from cbpupsis_shared.domains.academics import client as academics
from cbpupsis_shared.domains.auth.exceptions import (
    InsufficientRoleError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.curriculum import client as curriculum
from cbpupsis_shared.domains.enrollment import client as enrollment
from cbpupsis_shared.domains.enrollment.constants import (
    ACTIVE_COURSE_ENROLLMENT_STATUSES,
)
from cbpupsis_shared.domains.evaluations import repository
from cbpupsis_shared.domains.evaluations.constants import (
    EVALUATION_PERIOD_OPEN_EVENT,
    QUESTIONS,
    RATING_MAX,
    RATING_MIN,
    RESULT_READER_POSITIONS,
)
from cbpupsis_shared.domains.evaluations.exceptions import (
    EvaluationAlreadySubmittedError,
    EvaluationPeriodClosedError,
)
from cbpupsis_shared.domains.evaluations.schemas import (
    EvaluableSection,
    EvaluationPeriodRead,
    EvaluationQuestion,
    EvaluationResultPage,
    EvaluationSubmit,
    EvaluationSubmitted,
    QuestionResult,
    SectionEvaluationResult,
    StudentEvaluationList,
)
from cbpupsis_shared.domains.sections import client as sections
from cbpupsis_shared.domains.users import client as users
from cbpupsis_shared.outbox import publish_once

_shuffler = secrets.SystemRandom()


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime) -> datetime:
    # SQLite drops the zone; the contract always speaks UTC.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_open(period, now: datetime) -> bool:
    return _utc(period.start_date) <= now <= _utc(period.end_date)


def _select_period(periods: Sequence, now: datetime):
    """The open period, else the next to open, else the last to close."""
    open_now = [period for period in periods if _is_open(period, now)]
    if open_now:
        return max(open_now, key=lambda period: _utc(period.start_date))
    upcoming = [period for period in periods if _utc(period.start_date) > now]
    if upcoming:
        return min(upcoming, key=lambda period: _utc(period.start_date))
    if periods:
        return max(periods, key=lambda period: _utc(period.end_date))
    return None


def _period_read(period, now: datetime) -> EvaluationPeriodRead:
    return EvaluationPeriodRead(
        id=period.id,
        academic_term_id=period.academic_term_id,
        opens_at=_utc(period.start_date),
        closes_at=_utc(period.end_date),
        is_open=_is_open(period, now),
    )


def _questions() -> list[EvaluationQuestion]:
    return [EvaluationQuestion(id=qid, text=text) for qid, text in QUESTIONS]


async def _section_details(db: AsyncSession, records) -> tuple[dict, dict]:
    courses = {
        course.id: course
        for course in await curriculum.schedule_courses(
            db, list({record.course_id for record in records})
        )
    }
    names = await users.schedule_names(
        db, list({record.faculty_id for record in records if record.faculty_id})
    )
    return courses, names


async def list_student_evaluations(
    db: AsyncSession, *, student_id: uuid.UUID
) -> StudentEvaluationList:
    """List the caller's enrolled sections for the period, each with its
    instructor and whether the caller already evaluated it (AC-FORM-001.1)."""
    now = _now()
    period = _select_period(await repository.list_active_periods(db), now)
    if period is None:
        return StudentEvaluationList(period=None, questions=_questions(), sections=[])
    enrolled = await enrollment.enrolled_sections(
        db, student_id, period.academic_term_id
    )
    records = await sections.record_sections(db, [row.section_id for row in enrolled])
    courses, names = await _section_details(db, records)
    evaluated = await repository.evaluated_section_ids(
        db, student_id=student_id, section_ids=[record.id for record in records]
    )
    items = [
        EvaluableSection(
            section_id=record.id,
            section_name=record.section_name,
            course_code=getattr(courses.get(record.course_id), "course_code", None),
            course_title=getattr(courses.get(record.course_id), "title", None),
            instructor_name=names.get(record.faculty_id),
            evaluated=record.id in evaluated,
        )
        for record in records
    ]
    items.sort(key=lambda item: (item.course_code or "", item.section_name))
    return StudentEvaluationList(
        period=_period_read(period, now), questions=_questions(), sections=items
    )


async def submit_evaluation(
    db: AsyncSession, *, student_id: uuid.UUID, data: EvaluationSubmit
) -> EvaluationSubmitted:
    """Store one evaluation as two unlinked rows (AC-FORM-001.2 to .4, .6, .7).

    Order of checks: a section the caller is not enrolled in is 404 whatever
    the period (AC-FORM-001.7); then the term's period must be open
    (AC-FORM-001.6); then the caller must not have evaluated it (AC-FORM-001.4).
    """
    records = await sections.record_sections(db, [data.section_id])
    if not records:
        raise ResourceNotFoundError
    record = records[0]
    enrolled = await enrollment.enrolled_sections(
        db, student_id, record.academic_term_id
    )
    if record.id not in {row.section_id for row in enrolled}:
        raise ResourceNotFoundError

    now = _now()
    periods = await repository.list_active_periods(
        db, academic_term_id=record.academic_term_id
    )
    period = _select_period(periods, now)
    if period is None or not _is_open(period, now):
        raise EvaluationPeriodClosedError(
            _utc(period.start_date) if period else None,
            _utc(period.end_date) if period else None,
        )

    if await repository.evaluated_section_ids(
        db, student_id=student_id, section_ids=[record.id]
    ):
        raise EvaluationAlreadySubmittedError

    repository.add_evaluated_mark(
        db,
        student_id=student_id,
        section_id=record.id,
        evaluation_period_id=period.id,
    )
    repository.add_answers(
        db,
        section_id=record.id,
        ratings=dict(data.ratings),
        comment=data.comment,
        submitted_on=now.date(),
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        # A concurrent submission for the same section won the unique mark.
        await db.rollback()
        raise EvaluationAlreadySubmittedError from exc
    return EvaluationSubmitted(section_id=record.id)


def _results(record, course, instructor_name, answers) -> SectionEvaluationResult:
    minimum = settings.evaluation_min_responses
    count = len(answers)
    base = {
        "section_id": record.id,
        "section_name": record.section_name,
        "academic_term_id": record.academic_term_id,
        "course_code": getattr(course, "course_code", None),
        "course_title": getattr(course, "title", None),
        "instructor_name": instructor_name,
        "response_count": count,
        "minimum_responses": minimum,
    }
    if count < minimum:
        return SectionEvaluationResult(
            **base, insufficient_responses=True, questions=[], comments=[]
        )
    questions = []
    for question_id, text in QUESTIONS:
        counts = {str(value): 0 for value in range(RATING_MIN, RATING_MAX + 1)}
        total = 0
        answered = 0
        for ratings, _comment in answers:
            value = ratings.get(question_id)
            if isinstance(value, int) and str(value) in counts:
                counts[str(value)] += 1
                total += value
                answered += 1
        questions.append(
            QuestionResult(
                question_id=question_id,
                text=text,
                counts=counts,
                average=round(total / answered, 2) if answered else 0.0,
            )
        )
    comments = [comment for _ratings, comment in answers if comment]
    _shuffler.shuffle(comments)
    return SectionEvaluationResult(
        **base, insufficient_responses=False, questions=questions, comments=comments
    )


async def _build_results(db: AsyncSession, records) -> list[SectionEvaluationResult]:
    courses, names = await _section_details(db, records)
    return [
        _results(
            record,
            courses.get(record.course_id),
            names.get(record.faculty_id),
            await repository.list_answers(db, record.id),
        )
        for record in records
    ]


async def faculty_section_results(
    db: AsyncSession, *, faculty_id: uuid.UUID, section_id: uuid.UUID
) -> SectionEvaluationResult:
    """Results for one of the caller's own sections; 404 for anyone else's."""
    await sections.get_owned_section(db, faculty_id=faculty_id, section_id=section_id)
    records = await sections.record_sections(db, [section_id])
    if not records:
        raise ResourceNotFoundError
    return (await _build_results(db, records))[0]


async def admin_results(
    db: AsyncSession,
    *,
    position: str,
    department_id: str | None,
    college_id: str | None,
    academic_term_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
    limit: int = 20,
    offset: int = 0,
) -> EvaluationResultPage:
    """Results for sections in the caller's scope: a Chair's department, a
    Dean's college. A ``section_id`` outside that scope is 404.

    Without ``section_id`` the page lists one term's sections: ``academic_term_id``
    when given, else the term of the current evaluation period, else the
    current academic term.
    """
    if position not in RESULT_READER_POSITIONS:
        raise InsufficientRoleError
    if (position == "chairperson" and not department_id) or (
        position == "dean" and not college_id
    ):
        scoped_ids: list[uuid.UUID] = []
    else:
        courses = await curriculum.list_catalog_courses(
            db, position=position, department_id=department_id, college_id=college_id
        )
        scoped_ids = await sections.ids_for_courses(db, [row.id for row in courses])

    if section_id is not None:
        if section_id not in set(scoped_ids):
            raise ResourceNotFoundError
        records = await sections.record_sections(db, [section_id])
        if not records:
            raise ResourceNotFoundError
        return EvaluationResultPage(
            items=await _build_results(db, records),
            total=1,
            limit=limit,
            offset=offset,
        )

    term_id = academic_term_id
    if term_id is None:
        period = _select_period(await repository.list_active_periods(db), _now())
        if period is not None:
            term_id = period.academic_term_id
        else:
            term = await academics.get_current_term(db)
            term_id = term.id if term is not None else None
    if term_id is None:
        return EvaluationResultPage(items=[], total=0, limit=limit, offset=offset)

    records = [
        record
        for record in await sections.record_sections(db, scoped_ids)
        if record.academic_term_id == term_id
    ]
    courses, _names = await _section_details(db, records)
    records.sort(
        key=lambda record: (
            getattr(courses.get(record.course_id), "course_code", "") or "",
            record.section_name,
        )
    )
    page = records[offset : offset + limit]
    return EvaluationResultPage(
        items=await _build_results(db, page),
        total=len(records),
        limit=limit,
        offset=offset,
    )


async def notify_open_periods(
    db: AsyncSession, *, as_of: datetime | None = None
) -> int:
    """Tell students with pending evaluations that a period is open. Commits.

    Run daily. No endpoint opens a period (they are configured as data), so
    the job finds every active period open at ``as_of`` and stages one
    ``evaluations.period_open`` per student with at least one class left to
    evaluate. :func:`publish_once` keys it by period and student, so a student
    hears once per period however often the job runs. Returns how many were
    staged.
    """
    now = _utc(as_of) if as_of is not None else _now()
    staged = 0
    for period in await repository.list_active_periods(db):
        if not _is_open(period, now):
            continue
        enrolled = [
            row
            for row in await enrollment.list_term_course_enrollments(
                db, period.academic_term_id
            )
            if row.status in ACTIVE_COURSE_ENROLLMENT_STATUSES
        ]
        evaluated = await repository.evaluated_pairs(
            db, section_ids={row.section_id for row in enrolled}
        )
        pending: dict[uuid.UUID, set[uuid.UUID]] = {}
        for row in enrolled:
            if (row.student_id, row.section_id) not in evaluated:
                pending.setdefault(row.student_id, set()).add(row.section_id)
        if not pending:
            continue
        term = await academics.get_term_by_id(db, period.academic_term_id)
        label = term_label(term.academic_year, term.semester) if term else None
        for student_id in sorted(pending, key=str):
            staged += int(
                await publish_once(
                    db,
                    Event(
                        name=EVALUATION_PERIOD_OPEN_EVENT,
                        payload={
                            "user_id": str(student_id),
                            "period_id": str(period.id),
                            "academic_term_id": str(period.academic_term_id),
                            "term": label,
                            "opens_at": _utc(period.start_date).isoformat(),
                            "closes_at": _utc(period.end_date).isoformat(),
                            "pending_count": len(pending[student_id]),
                        },
                    ),
                    key=f"{EVALUATION_PERIOD_OPEN_EVENT}:{period.id}:{student_id}",
                )
            )
    await db.commit()
    return staged
