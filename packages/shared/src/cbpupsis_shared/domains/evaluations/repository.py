"""Data access for faculty evaluations. CRUD only: no rules, no authorization.

The answers and the evaluated mark are written by separate functions and read
by separate queries; nothing here joins the two tables.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.evaluations import (
    FacultyEvaluation,
    FacultyEvaluationPeriod,
    FacultyEvaluationTag,
)


async def list_active_periods(
    db: AsyncSession, *, academic_term_id: uuid.UUID | None = None
) -> list[FacultyEvaluationPeriod]:
    """Read the active evaluation periods, optionally for one term.

    SQL::

        SELECT * FROM faculty_evaluation_periods
        WHERE is_active AND (:term_id IS NULL OR academic_term_id = :term_id)
        ORDER BY start_date;
    """
    query = select(FacultyEvaluationPeriod).where(FacultyEvaluationPeriod.is_active)
    if academic_term_id is not None:
        query = query.where(
            FacultyEvaluationPeriod.academic_term_id == academic_term_id
        )
    return list(await db.scalars(query.order_by(FacultyEvaluationPeriod.start_date)))


async def evaluated_section_ids(
    db: AsyncSession, *, student_id: uuid.UUID, section_ids: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    """Read which of ``section_ids`` carry the student's evaluated mark.

    SQL::

        SELECT section_id FROM faculty_evaluation_tags
        WHERE student_id = :student_id AND section_id IN (:section_ids);
    """
    if not section_ids:
        return set()
    return set(
        await db.scalars(
            select(FacultyEvaluationTag.section_id).where(
                FacultyEvaluationTag.student_id == student_id,
                FacultyEvaluationTag.section_id.in_(section_ids),
            )
        )
    )


async def evaluated_pairs(
    db: AsyncSession, *, section_ids: Collection[uuid.UUID]
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    """Read every (student, section) "already evaluated" mark for ``section_ids``.

    SQL::

        SELECT student_id, section_id FROM faculty_evaluation_tags
        WHERE section_id IN (:section_ids);
    """
    if not section_ids:
        return set()
    rows = await db.execute(
        select(FacultyEvaluationTag.student_id, FacultyEvaluationTag.section_id).where(
            FacultyEvaluationTag.section_id.in_(section_ids)
        )
    )
    return {(row[0], row[1]) for row in rows}


def add_evaluated_mark(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    section_id: uuid.UUID,
    evaluation_period_id: uuid.UUID,
) -> None:
    """Stage the "evaluated" mark: who and which section, never any answer.

    SQL::

        INSERT INTO faculty_evaluation_tags
            (id, student_id, section_id, evaluation_period_id, has_submitted)
        VALUES (:random_id, :student_id, :section_id, :period_id, true);
    """
    db.add(
        FacultyEvaluationTag(
            student_id=student_id,
            section_id=section_id,
            evaluation_period_id=evaluation_period_id,
        )
    )


def add_answers(
    db: AsyncSession,
    *,
    section_id: uuid.UUID,
    ratings: dict[str, Any],
    comment: str | None,
    submitted_on: date,
) -> None:
    """Stage one anonymous answers row: section, ratings, comment, and the day.

    SQL::

        INSERT INTO faculty_evaluations (id, section_id, ratings, comments,
            submitted_on)
        VALUES (:random_id, :section_id, :ratings, :comment, :day);
    """
    db.add(
        FacultyEvaluation(
            section_id=section_id,
            ratings=ratings,
            comments=comment,
            submitted_on=submitted_on,
        )
    )


async def list_answers(
    db: AsyncSession, section_id: uuid.UUID
) -> list[tuple[dict[str, Any], str | None]]:
    """Read every answer's ratings and comment for one section, unordered.

    SQL::

        SELECT ratings, comments FROM faculty_evaluations
        WHERE section_id = :section_id;
    """
    rows = await db.execute(
        select(FacultyEvaluation.ratings, FacultyEvaluation.comments).where(
            FacultyEvaluation.section_id == section_id
        )
    )
    return [(ratings, comment) for ratings, comment in rows.all()]
