"""SQL for academic terms, calendar events, and holidays.

Only this module builds SQL or calls into the session for academic terms and events.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import date
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academics import AcademicEvent, AcademicTerm


async def get_current_term(db: AsyncSession) -> AcademicTerm | None:
    """Return the active academic term marked current, or the newest term.

    SQL::

        SELECT academic_terms.id, academic_terms.academic_year,
               academic_terms.semester, academic_terms.is_current,
               academic_terms.start_date, academic_terms.end_date,
               academic_terms.early_enrollment_start,
               academic_terms.early_enrollment_end,
               academic_terms.regular_enrollment_start,
               academic_terms.regular_enrollment_end,
               academic_terms.late_enrollment_end,
               academic_terms.add_drop_deadline,
               academic_terms.grade_submission_deadline
        FROM academic_terms
        WHERE academic_terms.is_current IS true
        LIMIT 1
    """
    stmt = (
        select(AcademicTerm)
        .where(AcademicTerm.is_current.is_(True))
        .order_by(AcademicTerm.start_date.desc())
        .limit(1)
    )
    term = await db.scalar(stmt)
    if term is None:
        fallback_stmt = (
            select(AcademicTerm).order_by(AcademicTerm.start_date.desc()).limit(1)
        )
        term = await db.scalar(fallback_stmt)
    return term


async def get_term_by_year_and_semester(
    db: AsyncSession, academic_year: str, semester: str
) -> AcademicTerm | None:
    """Return the academic term matching the year and semester.

    SQL::

        SELECT academic_terms.id, academic_terms.academic_year,
               academic_terms.semester, academic_terms.is_current,
               academic_terms.start_date, academic_terms.end_date
        FROM academic_terms
        WHERE academic_terms.academic_year = :academic_year
          AND academic_terms.semester = :semester
        LIMIT 1
    """
    stmt = (
        select(AcademicTerm)
        .where(
            AcademicTerm.academic_year == academic_year,
            AcademicTerm.semester == semester,
        )
        .limit(1)
    )
    return await db.scalar(stmt)


async def terms_after(db: AsyncSession, start_date):
    """Read calendar candidates after a grade's source semester.

    SQL::

        SELECT * FROM academic_terms WHERE start_date > :start_date
        ORDER BY start_date, end_date, id;
    """
    return list(
        await db.scalars(
            select(AcademicTerm)
            .where(AcademicTerm.start_date > start_date)
            .order_by(AcademicTerm.start_date, AcademicTerm.end_date, AcademicTerm.id)
        )
    )


async def list_events_for_term(
    db: AsyncSession, term_id: uuid.UUID, *, today: date, limit: int = 10
) -> list[AcademicEvent]:
    """Return a term's academic events that have not finished by ``today``.

    SQL::

        SELECT academic_events.id, academic_events.academic_term_id,
               academic_events.title, academic_events.description,
               academic_events.start_date, academic_events.end_date,
               academic_events.event_type
        FROM academic_events
        WHERE academic_events.academic_term_id = :term_id
          AND coalesce(academic_events.end_date, academic_events.start_date) >= :today
        ORDER BY academic_events.start_date ASC
        LIMIT :limit
    """
    stmt = (
        select(AcademicEvent)
        .where(
            AcademicEvent.academic_term_id == term_id,
            func.coalesce(AcademicEvent.end_date, AcademicEvent.start_date) >= today,
        )
        .order_by(AcademicEvent.start_date.asc())
        .limit(limit)
    )
    result = await db.scalars(stmt)
    return list(result)


async def list_terms(
    db: AsyncSession, ids: Collection[uuid.UUID]
) -> list[AcademicTerm]:
    """Read only terms referenced by the caller's record.

    SQL::

        SELECT * FROM academic_terms WHERE id IN (:ids);
    """
    if not ids:
        return []
    return list(await db.scalars(select(AcademicTerm).where(AcademicTerm.id.in_(ids))))


async def list_all_terms(db: AsyncSession) -> list[AcademicTerm]:
    """Read every academic term, current first, then newest first.

    SQL::

        SELECT * FROM academic_terms
        ORDER BY is_current DESC, start_date DESC, id;
    """
    return list(
        await db.scalars(
            select(AcademicTerm).order_by(
                AcademicTerm.is_current.desc(),
                AcademicTerm.start_date.desc(),
                AcademicTerm.id,
            )
        )
    )


async def find_terms(db: AsyncSession, year: str | None, semester: str | None):
    """Find a selected term or the current term; ambiguity is not hidden.

    SQL::

        SELECT * FROM academic_terms
        WHERE academic_year = :year AND semester = :semester LIMIT 2;
        SELECT * FROM academic_terms WHERE is_current = true LIMIT 2;
    """
    query = select(AcademicTerm)
    if year is None:
        query = query.where(AcademicTerm.is_current.is_(True))
    else:
        query = query.where(
            AcademicTerm.academic_year == year, AcademicTerm.semester == semester
        )
    return list(await db.scalars(query.limit(2)))


async def holidays(db: AsyncSession, term_id: uuid.UUID):
    """Read configured holidays, including inclusive multi-day closures.

    SQL::

        SELECT * FROM academic_events
        WHERE academic_term_id = :term_id AND lower(event_type) = 'holiday'
        ORDER BY start_date, id LIMIT 1001;
    """
    return list(
        await db.scalars(
            select(AcademicEvent)
            .where(
                AcademicEvent.academic_term_id == term_id,
                func.lower(AcademicEvent.event_type) == "holiday",
            )
            .order_by(AcademicEvent.start_date, AcademicEvent.id)
            .limit(1001)
        )
    )


async def get_term_row(db: AsyncSession, term_id: uuid.UUID) -> AcademicTerm | None:
    """Load one term for a calendar write.

    SQL::

        SELECT * FROM academic_terms WHERE id = :term_id;
    """
    return await db.get(AcademicTerm, term_id)


async def add_term(db: AsyncSession, values: dict[str, Any]) -> AcademicTerm:
    """Insert one term from column values and flush it.

    SQL::

        INSERT INTO academic_terms (...) VALUES (...);
    """
    term = AcademicTerm(**values)
    db.add(term)
    await db.flush()
    return term


async def update_term(
    db: AsyncSession, term: AcademicTerm, values: dict[str, Any]
) -> AcademicTerm:
    """Write column values onto a loaded term and flush.

    SQL::

        UPDATE academic_terms SET ... WHERE id = :term_id;
    """
    for column, value in values.items():
        setattr(term, column, value)
    await db.flush()
    return term


async def clear_current_flag(db: AsyncSession, keep_id: uuid.UUID) -> None:
    """Leave only one term marked current.

    SQL::

        UPDATE academic_terms SET is_current = false
        WHERE id <> :keep_id AND is_current IS true;
    """
    await db.execute(
        update(AcademicTerm)
        .where(AcademicTerm.id != keep_id, AcademicTerm.is_current.is_(True))
        .values(is_current=False)
    )


async def replace_holidays(
    db: AsyncSession,
    term_id: uuid.UUID,
    holidays: list[tuple[str, date, date | None]],
) -> None:
    """Swap a term's holiday events for the given ``(title, start, end)`` rows.

    SQL::

        DELETE FROM academic_events
        WHERE academic_term_id = :term_id AND lower(event_type) = 'holiday';
        INSERT INTO academic_events (academic_term_id, title, start_date,
                                     end_date, event_type)
        VALUES (:term_id, :title, :start, :end, 'holiday') ...;
    """
    await db.execute(
        delete(AcademicEvent).where(
            AcademicEvent.academic_term_id == term_id,
            func.lower(AcademicEvent.event_type) == "holiday",
        )
    )
    db.add_all(
        AcademicEvent(
            academic_term_id=term_id,
            title=title,
            start_date=start,
            end_date=end,
            event_type="holiday",
        )
        for title, start, end in holidays
    )
    await db.flush()


async def next_term_after(db: AsyncSession, start_date: date) -> AcademicTerm | None:
    """Return the first term that starts after ``start_date``.

    SQL::

        SELECT * FROM academic_terms WHERE start_date > :start_date
        ORDER BY start_date, id LIMIT 1;
    """
    return await db.scalar(
        select(AcademicTerm)
        .where(AcademicTerm.start_date > start_date)
        .order_by(AcademicTerm.start_date, AcademicTerm.id)
        .limit(1)
    )
