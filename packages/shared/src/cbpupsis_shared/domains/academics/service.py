"""Academic term, period, and calendar rules; no public term-management API."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academics import repository
from cbpupsis_shared.domains.academics.schemas import (
    AcademicEventRead,
    AcademicPeriodRead,
    AcademicTermRead,
    HolidayRead,
    TermRead,
)

#: Calendar dates are Philippine dates, so "today" is read there.
MANILA = ZoneInfo("Asia/Manila")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


async def get_current_term(db: AsyncSession) -> AcademicTermRead | None:
    """Return the currently active academic term."""
    row = await repository.get_current_term(db)
    if row is None:
        return None
    return AcademicTermRead.model_validate(row)


async def get_next_term(db: AsyncSession) -> AcademicTermRead | None:
    """Return the earliest academic term starting after the current term, if any."""
    current = await repository.get_current_term(db)
    if current is None:
        return None
    upcoming = await repository.terms_after(db, current.start_date)
    if not upcoming:
        return None
    return AcademicTermRead.model_validate(upcoming[0])


async def list_all_terms(db: AsyncSession) -> list[AcademicTermRead]:
    """Return every academic term, current first, then newest first."""
    rows = await repository.list_all_terms(db)
    return [AcademicTermRead.model_validate(row) for row in rows]


async def get_term_by_id(
    db: AsyncSession, term_id: uuid.UUID
) -> AcademicTermRead | None:
    """Return the academic term with ``term_id``, or None."""
    rows = await repository.list_terms(db, [term_id])
    if not rows:
        return None
    return AcademicTermRead.model_validate(rows[0])


async def get_term(
    db: AsyncSession, academic_year: str, semester: str
) -> AcademicTermRead | None:
    """Return the specified academic term, or None."""
    row = await repository.get_term_by_year_and_semester(db, academic_year, semester)
    if row is None:
        return None
    return AcademicTermRead.model_validate(row)


async def get_academic_term(
    db: AsyncSession, term_id: uuid.UUID
) -> AcademicTermRead | None:
    """Return the academic term matching the term ID, or None."""
    rows = await repository.list_terms(db, [term_id])
    if not rows:
        return None
    return AcademicTermRead.model_validate(rows[0])


def get_term_periods(
    term: AcademicTermRead, as_of: datetime | None = None
) -> list[AcademicPeriodRead]:
    """Calculate open and upcoming periods (within 7 days) for the term."""
    now = _to_utc(as_of or datetime.now(UTC))
    periods: list[AcademicPeriodRead] = []

    # 1. Enrollment Period
    open_enrl = term.early_enrollment_start or term.regular_enrollment_start
    close_enrl = term.late_enrollment_end or term.regular_enrollment_end
    if open_enrl and close_enrl:
        o_enrl = _to_utc(open_enrl)
        c_enrl = _to_utc(close_enrl)
        is_open = o_enrl <= now <= c_enrl
        opens_within_7_days = (o_enrl > now) and (
            (o_enrl - now).total_seconds() <= 7 * 86400
        )

        if is_open or opens_within_7_days:
            diff_seconds = (
                (c_enrl - now).total_seconds()
                if is_open
                else (o_enrl - now).total_seconds()
            )
            days_remaining = max(0, int(diff_seconds // 86400))
            periods.append(
                AcademicPeriodRead(
                    type="ENROLLMENT",
                    label=f"{term.semester} Enrollment",
                    opens_at=o_enrl,
                    closes_at=c_enrl,
                    is_open=is_open,
                    days_remaining=days_remaining,
                )
            )

    # 2. Add/Drop Period (Adjustment Period)
    if term.regular_enrollment_start and term.add_drop_deadline:
        o_adj = _to_utc(term.regular_enrollment_end or term.regular_enrollment_start)
        c_adj = _to_utc(term.add_drop_deadline)
        is_open = o_adj <= now <= c_adj
        opens_within_7_days = (o_adj > now) and (
            (o_adj - now).total_seconds() <= 7 * 86400
        )

        if is_open or opens_within_7_days:
            diff_seconds = (
                (c_adj - now).total_seconds()
                if is_open
                else (o_adj - now).total_seconds()
            )
            days_remaining = max(0, int(diff_seconds // 86400))
            periods.append(
                AcademicPeriodRead(
                    type="ADD_DROP",
                    label="Adjustment Period",
                    opens_at=o_adj,
                    closes_at=c_adj,
                    is_open=is_open,
                    days_remaining=days_remaining,
                )
            )

    return periods


async def list_upcoming_events(
    db: AsyncSession, term_id: uuid.UUID, limit: int = 10
) -> list[AcademicEventRead]:
    """Return the term's calendar events that have not finished, soonest first."""
    today = datetime.now(MANILA).date()
    rows = await repository.list_events_for_term(db, term_id, today=today, limit=limit)
    events: list[AcademicEventRead] = []
    for r in rows:
        starts_at = datetime.combine(r.start_date, time.min, tzinfo=UTC)
        ends_date = r.end_date or r.start_date
        ends_at = datetime.combine(ends_date, time.max, tzinfo=UTC)
        is_multi_day = bool(r.end_date and r.end_date > r.start_date)
        events.append(
            AcademicEventRead(
                id=f"evt_{str(r.id)[:8]}",
                title=r.title,
                starts_at=starts_at,
                ends_at=ends_at,
                is_multi_day=is_multi_day,
                category=(r.event_type or "ACADEMIC_CALENDAR").upper(),
                description=r.description,
            )
        )
    return events


async def record_terms(db: AsyncSession, ids: Collection[uuid.UUID]) -> list[TermRead]:
    return [
        TermRead.model_validate(row) for row in await repository.list_terms(db, ids)
    ]


async def correction_window_terms(db: AsyncSession, start_date):
    """Expose actual academic-term dates and classification to grading."""
    return [
        AcademicTermRead.model_validate(row)
        for row in await repository.terms_after(db, start_date)
    ]


async def resolve_term(
    db: AsyncSession, year: str | None, semester: str | None
) -> TermRead | None:
    rows = await repository.find_terms(db, year, semester)
    return TermRead.model_validate(rows[0]) if len(rows) == 1 else None


async def holidays(db: AsyncSession, term_id: uuid.UUID) -> list[HolidayRead]:
    return [
        HolidayRead.model_validate(row)
        for row in await repository.holidays(db, term_id)
    ]


async def next_term(db: AsyncSession, after: date) -> AcademicTermRead | None:
    """Return the first term starting after ``after``, or None."""
    row = await repository.next_term_after(db, after)
    return None if row is None else AcademicTermRead.model_validate(row)


async def create_term(
    db: AsyncSession,
    values: dict[str, Any],
    holidays: list[tuple[str, date, date | None]],
) -> AcademicTermRead:
    """Insert a term and its holidays; the caller commits."""
    row = await repository.add_term(db, values)
    if values.get("is_current"):
        await repository.clear_current_flag(db, row.id)
    await repository.replace_holidays(db, row.id, holidays)
    return AcademicTermRead.model_validate(row)


async def update_term(
    db: AsyncSession,
    term_id: uuid.UUID,
    values: dict[str, Any],
    holidays: list[tuple[str, date, date | None]] | None = None,
) -> AcademicTermRead | None:
    """Write term columns (and holidays when given); the caller commits."""
    row = await repository.get_term_row(db, term_id)
    if row is None:
        return None
    await repository.update_term(db, row, values)
    if values.get("is_current"):
        await repository.clear_current_flag(db, row.id)
    if holidays is not None:
        await repository.replace_holidays(db, row.id, holidays)
    return AcademicTermRead.model_validate(row)
