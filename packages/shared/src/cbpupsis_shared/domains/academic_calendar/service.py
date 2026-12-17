"""Academic calendar rules: one order check, closed-period guard, audit, reads.

The calendar is stored on ``academic_terms`` (owned by the academics domain) and
holidays on ``academic_events``; this domain reaches both through the academics
client. Every period check (enrollment, add and drop) reads its window through
:func:`enrollment_window` and :func:`add_drop_window`, so a saved calendar is the
one source they follow.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academic_calendar.constants import (
    AUDIT_TARGET_TYPE,
    DAY_CLOSES,
    DAY_OPENS,
    MANILA,
    PERIOD_EXTENDED_ACTION,
    TERM_CREATED_ACTION,
    TERM_UPDATED_ACTION,
    CalendarPeriod,
    EnrollmentPeriodType,
)
from cbpupsis_shared.domains.academic_calendar.exceptions import (
    CalendarDatesOutOfOrderError,
    CalendarPeriodClosedError,
    CalendarTermAlreadyExistsError,
    CalendarValidationError,
)
from cbpupsis_shared.domains.academic_calendar.schemas import (
    CurrentCalendarRead,
    EnrollmentPeriodRead,
    HolidayRead,
    PeriodExtensionWrite,
    TermCalendarList,
    TermCalendarRead,
    TermCalendarWrite,
)
from cbpupsis_shared.domains.academics import client as academics
from cbpupsis_shared.domains.academics.schemas import AcademicTermRead
from cbpupsis_shared.domains.audit import client as audit
from cbpupsis_shared.domains.auth.exceptions import ResourceNotFoundError

_PERIOD_ORDER = (
    EnrollmentPeriodType.EARLY,
    EnrollmentPeriodType.REGULAR,
    EnrollmentPeriodType.LATE,
)
Holiday = tuple[str, date, date | None]


# --- Time conversion -------------------------------------------------------


def opens_at(day: date) -> datetime:
    """The first second of ``day`` in Philippine time, as a UTC instant."""
    return datetime.combine(day, DAY_OPENS, MANILA).astimezone(UTC)


def closes_at(day: date) -> datetime:
    """The last second (23:59:59) of ``day`` in Philippine time, in UTC."""
    return datetime.combine(day, DAY_CLOSES, MANILA).astimezone(UTC)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _manila_date(value: datetime | None) -> date | None:
    return None if value is None else _utc(value).astimezone(MANILA).date()


def _now(as_of: datetime | None) -> datetime:
    return _utc(as_of or datetime.now(UTC))


# --- Period windows every check reads --------------------------------------


def enrollment_window(term: AcademicTermRead) -> tuple[datetime, datetime] | None:
    """From the first enrollment period's start to the last one's end, in UTC."""
    start = term.early_enrollment_start or term.regular_enrollment_start
    end = term.late_enrollment_end or term.regular_enrollment_end
    if start is None or end is None:
        return None
    return _utc(start), _utc(end)


def add_drop_window(term: AcademicTermRead) -> tuple[datetime, datetime] | None:
    """From regular enrollment's start to the add and drop deadline, in UTC."""
    start = term.regular_enrollment_start or term.early_enrollment_start
    end = term.add_drop_deadline
    if start is None or end is None:
        return None
    return _utc(start), _utc(end)


def is_open(window: tuple[datetime, datetime], as_of: datetime) -> bool:
    """Both ends inclusive: open at 23:59:59 of the end date, closed after."""
    start, end = window
    return start <= _utc(as_of) <= end


# --- The calendar as plain dates -------------------------------------------


@dataclass(frozen=True)
class CalendarDates:
    """One term's calendar in Philippine dates; what the order check reads."""

    term_start: date
    term_end: date
    final_exams_start: date | None
    periods: dict[EnrollmentPeriodType, tuple[date, date]]
    add_drop_deadline: date | None
    grade_submission_deadline: date | None
    holidays: list[Holiday] = field(default_factory=list)

    def ordered_periods(self) -> list[tuple[EnrollmentPeriodType, date, date]]:
        return [
            (kind, *self.periods[kind])
            for kind in _PERIOD_ORDER
            if kind in self.periods
        ]


def _period_field(kind: EnrollmentPeriodType, end: str) -> str:
    return f"enrollmentPeriods.{kind.value}.{end}"


def check_order(dates: CalendarDates) -> None:
    """Refuse any two dates out of order, naming both (AC-ACAD-003.2 to .4).

    The order is term start, enrollment start, enrollment end, final exams,
    term end. Enrollment periods run EARLY, REGULAR, LATE without overlapping
    (end dates are inclusive, so the next period starts a later day). The add
    and drop deadline is not before enrollment closes, and the grade deadline is
    not before the term ends.
    """

    def require(
        first: str, a: date | None, second: str, b: date | None, *, strict=False
    ):
        if a is None or b is None:
            return
        if b < a or (strict and b == a):
            raise CalendarDatesOutOfOrderError(first, second)

    periods = dates.ordered_periods()
    for kind, start, end in periods:
        require(_period_field(kind, "start"), start, _period_field(kind, "end"), end)
    for (prev, _, prev_end), (nxt, nxt_start, _) in pairwise(periods):
        if nxt_start <= prev_end:
            raise CalendarDatesOutOfOrderError(
                _period_field(prev, "end"),
                _period_field(nxt, "start"),
                f"The {nxt.value} enrollment period overlaps the {prev.value} period.",
            )
    if periods:
        first_kind, first_start, _ = periods[0]
        last_kind, _, last_end = periods[-1]
        require(
            "termStart",
            dates.term_start,
            _period_field(first_kind, "start"),
            first_start,
        )
        require(
            _period_field(last_kind, "end"),
            last_end,
            "finalExamsStart",
            dates.final_exams_start,
        )
        require(
            _period_field(last_kind, "end"),
            last_end,
            "addDropDeadline",
            dates.add_drop_deadline,
        )
        if dates.final_exams_start is None:
            require(
                _period_field(last_kind, "end"), last_end, "termEnd", dates.term_end
            )
    else:
        require(
            "termStart", dates.term_start, "finalExamsStart", dates.final_exams_start
        )
    require("finalExamsStart", dates.final_exams_start, "termEnd", dates.term_end)
    require("termStart", dates.term_start, "termEnd", dates.term_end)
    require(
        "termEnd",
        dates.term_end,
        "gradeSubmissionDeadline",
        dates.grade_submission_deadline,
    )
    for index, (_, start, end) in enumerate(dates.holidays):
        require(f"holidays[{index}].start", start, f"holidays[{index}].end", end)


def _from_write(payload: TermCalendarWrite) -> CalendarDates:
    periods: dict[EnrollmentPeriodType, tuple[date, date]] = {}
    for period in payload.enrollment_periods:
        if period.type in periods:
            raise CalendarValidationError(
                f"The {period.type.value} enrollment period is listed twice.",
                "enrollmentPeriods",
            )
        periods[period.type] = (period.start, period.end)
    if EnrollmentPeriodType.REGULAR not in periods:
        raise CalendarValidationError(
            "The REGULAR enrollment period is required.", "enrollmentPeriods"
        )
    return CalendarDates(
        term_start=payload.term_start,
        term_end=payload.term_end,
        final_exams_start=payload.final_exams_start,
        periods=periods,
        add_drop_deadline=payload.add_drop_deadline,
        grade_submission_deadline=payload.grade_submission_deadline,
        holidays=[(h.name.strip(), h.start, h.end) for h in payload.holidays],
    )


def _from_term(term: AcademicTermRead, holidays: list[Holiday]) -> CalendarDates:
    periods: dict[EnrollmentPeriodType, tuple[date, date]] = {}
    early = (
        _manila_date(term.early_enrollment_start),
        _manila_date(term.early_enrollment_end),
    )
    regular = (
        _manila_date(term.regular_enrollment_start),
        _manila_date(term.regular_enrollment_end),
    )
    late_end = _manila_date(term.late_enrollment_end)
    late_start = _manila_date(term.late_enrollment_start)
    if late_start is None and late_end is not None and regular[1] is not None:
        # Terms stored before late_enrollment_start existed: LATE follows REGULAR.
        late_start = regular[1] + timedelta(days=1)
    for kind, (start, end) in (
        (EnrollmentPeriodType.EARLY, early),
        (EnrollmentPeriodType.REGULAR, regular),
        (EnrollmentPeriodType.LATE, (late_start, late_end)),
    ):
        if start is not None and end is not None:
            periods[kind] = (start, end)
    return CalendarDates(
        term_start=term.start_date or date.min,
        term_end=term.end_date or date.min,
        final_exams_start=term.final_exams_start,
        periods=periods,
        add_drop_deadline=_manila_date(term.add_drop_deadline),
        grade_submission_deadline=_manila_date(term.grade_submission_deadline),
        holidays=holidays,
    )


def _columns(dates: CalendarDates) -> dict[str, Any]:
    """Map Philippine dates onto the stored UTC instants and date columns."""

    def window(kind: EnrollmentPeriodType) -> tuple[datetime | None, datetime | None]:
        if kind not in dates.periods:
            return None, None
        start, end = dates.periods[kind]
        return opens_at(start), closes_at(end)

    early_start, early_end = window(EnrollmentPeriodType.EARLY)
    regular_start, regular_end = window(EnrollmentPeriodType.REGULAR)
    late_start, late_end = window(EnrollmentPeriodType.LATE)
    return {
        "start_date": dates.term_start,
        "end_date": dates.term_end,
        "final_exams_start": dates.final_exams_start,
        "early_enrollment_start": early_start,
        "early_enrollment_end": early_end,
        "regular_enrollment_start": regular_start,
        "regular_enrollment_end": regular_end,
        "late_enrollment_start": late_start,
        "late_enrollment_end": late_end,
        "add_drop_deadline": closes_at(dates.add_drop_deadline)
        if dates.add_drop_deadline
        else None,
        "grade_submission_deadline": closes_at(dates.grade_submission_deadline)
        if dates.grade_submission_deadline
        else None,
    }


def _snapshot(dates: CalendarDates) -> dict[str, Any]:
    """Old or new dates for the audit row, in the API's field names."""

    def iso(value: date | None) -> str | None:
        return None if value is None else value.isoformat()

    return {
        "termStart": iso(dates.term_start),
        "termEnd": iso(dates.term_end),
        "finalExamsStart": iso(dates.final_exams_start),
        "enrollmentPeriods": [
            {"type": kind.value, "start": iso(start), "end": iso(end)}
            for kind, start, end in dates.ordered_periods()
        ],
        "addDropDeadline": iso(dates.add_drop_deadline),
        "gradeSubmissionDeadline": iso(dates.grade_submission_deadline),
        "holidays": [
            {"name": name, "start": iso(start), "end": iso(end)}
            for name, start, end in dates.holidays
        ],
    }


def _period_spans(dates: CalendarDates) -> dict[str, tuple[date | None, date | None]]:
    """Each period as (start, end) dates, keyed by the name a 409 reports."""
    spans: dict[str, tuple[date | None, date | None]] = {
        kind.value: span for kind, span in dates.periods.items()
    }
    spans[CalendarPeriod.ADD_DROP.value] = (None, dates.add_drop_deadline)
    spans[CalendarPeriod.GRADE_SUBMISSION.value] = (
        None,
        dates.grade_submission_deadline,
    )
    spans["FINAL_EXAMS"] = (dates.final_exams_start, dates.term_end)
    spans["TERM"] = (dates.term_start, dates.term_end)
    return spans


def _refuse_closed_changes(
    old: CalendarDates, new: CalendarDates, now: datetime
) -> None:
    """A period that has already ended cannot be rewritten (AC-ACAD-003.5)."""
    new_spans = _period_spans(new)
    for name, span in _period_spans(old).items():
        end = span[1]
        if end is not None and closes_at(end) < now and new_spans.get(name) != span:
            raise CalendarPeriodClosedError(name)


# --- Reads -----------------------------------------------------------------


async def _holidays(db: AsyncSession, term_id: uuid.UUID) -> list[Holiday]:
    return [
        (row.title or "", row.start_date, row.end_date)
        for row in await academics.holidays(db, term_id)
    ]


def _read(
    term: AcademicTermRead, holidays: list[Holiday], now: datetime
) -> TermCalendarRead:
    dates = _from_term(term, holidays)
    return TermCalendarRead(
        term_id=term.id,
        academic_year=term.academic_year,
        semester=term.semester,
        is_current=term.is_current,
        term_start=dates.term_start,
        term_end=dates.term_end,
        final_exams_start=dates.final_exams_start,
        enrollment_periods=[
            EnrollmentPeriodRead(
                type=kind,
                start=start,
                end=end,
                starts_at=opens_at(start),
                ends_at=closes_at(end),
                is_open=opens_at(start) <= now <= closes_at(end),
            )
            for kind, start, end in dates.ordered_periods()
        ],
        add_drop_deadline=dates.add_drop_deadline,
        add_drop_deadline_at=_utc(term.add_drop_deadline)
        if term.add_drop_deadline
        else None,
        grade_submission_deadline=dates.grade_submission_deadline,
        grade_submission_deadline_at=_utc(term.grade_submission_deadline)
        if term.grade_submission_deadline
        else None,
        holidays=[
            HolidayRead(name=name, start=start, end=end)
            for name, start, end in holidays
        ],
    )


async def _term_read(
    db: AsyncSession, term: AcademicTermRead, now: datetime
) -> TermCalendarRead:
    return _read(term, await _holidays(db, term.id), now)


async def current_and_next(
    db: AsyncSession, *, as_of: datetime | None = None
) -> CurrentCalendarRead:
    """The current term and the one after it (AC-ACAD-003.9)."""
    now = _now(as_of)
    current = await academics.get_current_term(db)
    if current is None:
        return CurrentCalendarRead(current=None, next=None)
    following = (
        await academics.next_term(db, current.start_date)
        if current.start_date is not None
        else None
    )
    return CurrentCalendarRead(
        current=await _term_read(db, current, now),
        next=None if following is None else await _term_read(db, following, now),
    )


async def list_terms(
    db: AsyncSession, *, as_of: datetime | None = None
) -> TermCalendarList:
    """Every term, current first, then newest first (admin page)."""
    now = _now(as_of)
    items = [
        await _term_read(db, term, now) for term in await academics.list_all_terms(db)
    ]
    return TermCalendarList(items=items, total=len(items))


# --- Writes ----------------------------------------------------------------


def _stage_audit(
    db: AsyncSession,
    *,
    action: str,
    actor_id: uuid.UUID,
    term_id: uuid.UUID,
    old: CalendarDates | None,
    new: CalendarDates,
    now: datetime,
    payload: dict[str, Any] | None = None,
) -> None:
    audit.stage(
        db,
        action=action,
        actor_id=actor_id,
        target_type=AUDIT_TARGET_TYPE,
        target_id=term_id,
        occurred_at=now,
        prior_state=None if old is None else _snapshot(old),
        new_state=_snapshot(new),
        payload={"timestamp": now.isoformat(), **(payload or {})},
    )


async def create_term(
    db: AsyncSession,
    payload: TermCalendarWrite,
    *,
    actor_id: uuid.UUID,
    as_of: datetime | None = None,
) -> TermCalendarRead:
    """Save a new term's calendar after the order check (AC-ACAD-003.1, .7)."""
    now = _now(as_of)
    dates = _from_write(payload)
    check_order(dates)
    if (
        await academics.get_term(db, payload.academic_year, payload.semester)
        is not None
    ):
        raise CalendarTermAlreadyExistsError
    term = await academics.create_term(
        db,
        {
            "academic_year": payload.academic_year,
            "semester": payload.semester,
            "is_current": payload.is_current,
            **_columns(dates),
        },
        dates.holidays,
    )
    _stage_audit(
        db,
        action=TERM_CREATED_ACTION,
        actor_id=actor_id,
        term_id=term.id,
        old=None,
        new=dates,
        now=now,
    )
    await db.commit()
    return _read(term, dates.holidays, now)


async def _load(
    db: AsyncSession, term_id: uuid.UUID
) -> tuple[AcademicTermRead, CalendarDates]:
    term = await academics.get_term_by_id(db, term_id)
    if term is None:
        raise ResourceNotFoundError
    return term, _from_term(term, await _holidays(db, term_id))


async def update_term(
    db: AsyncSession,
    term_id: uuid.UUID,
    payload: TermCalendarWrite,
    *,
    actor_id: uuid.UUID,
    as_of: datetime | None = None,
) -> TermCalendarRead:
    """Replace a term's calendar; ended periods stay as they were."""
    now = _now(as_of)
    term, old = await _load(db, term_id)
    new = _from_write(payload)
    check_order(new)
    _refuse_closed_changes(old, new, now)
    same = await academics.get_term(db, payload.academic_year, payload.semester)
    if same is not None and same.id != term_id:
        raise CalendarTermAlreadyExistsError
    saved = await academics.update_term(
        db,
        term_id,
        {
            "academic_year": payload.academic_year,
            "semester": payload.semester,
            "is_current": payload.is_current or term.is_current,
            **_columns(new),
        },
        new.holidays,
    )
    if saved is None:
        raise ResourceNotFoundError
    _stage_audit(
        db,
        action=TERM_UPDATED_ACTION,
        actor_id=actor_id,
        term_id=term_id,
        old=old,
        new=new,
        now=now,
    )
    await db.commit()
    return _read(saved, new.holidays, now)


def _extended(
    old: CalendarDates, period: CalendarPeriod, new_end: date
) -> tuple[CalendarDates, date | None, str]:
    """The calendar with one period's end moved, its old end, and its field name."""
    if period in (CalendarPeriod.ADD_DROP, CalendarPeriod.GRADE_SUBMISSION):
        name = (
            "addDropDeadline"
            if period is CalendarPeriod.ADD_DROP
            else "gradeSubmissionDeadline"
        )
        attr = (
            "add_drop_deadline"
            if period is CalendarPeriod.ADD_DROP
            else "grade_submission_deadline"
        )
        return replace(old, **{attr: new_end}), getattr(old, attr), name
    kind = EnrollmentPeriodType(period.value)
    if kind not in old.periods:
        raise CalendarValidationError(
            f"This term has no {kind.value} enrollment period.", "period"
        )
    start, end = old.periods[kind]
    periods = {**old.periods, kind: (start, new_end)}
    return replace(old, periods=periods), end, _period_field(kind, "end")


async def extend_period(
    db: AsyncSession,
    term_id: uuid.UUID,
    payload: PeriodExtensionWrite,
    *,
    actor_id: uuid.UUID,
    as_of: datetime | None = None,
) -> TermCalendarRead:
    """Move an open period's end with a reason; applies at once (AC-ACAD-003.6)."""
    reason = payload.reason.strip()
    if not reason:
        raise CalendarValidationError("Enter the reason for the extension.", "reason")
    now = _now(as_of)
    _, old = await _load(db, term_id)
    new, old_end, field_name = _extended(old, payload.period, payload.new_end)
    if old_end is None:
        raise CalendarValidationError(
            f"This term has no {payload.period.value} period to extend.", "period"
        )
    if closes_at(old_end) < now:
        raise CalendarPeriodClosedError(payload.period.value)
    if payload.new_end <= old_end:
        raise CalendarDatesOutOfOrderError(
            field_name, "newEnd", "The new end date must be after the current end date."
        )
    check_order(new)
    saved = await academics.update_term(db, term_id, _columns(new))
    if saved is None:
        raise ResourceNotFoundError
    _stage_audit(
        db,
        action=PERIOD_EXTENDED_ACTION,
        actor_id=actor_id,
        term_id=term_id,
        old=old,
        new=new,
        now=now,
        payload={"period": payload.period.value, "reason": reason},
    )
    await db.commit()
    return _read(saved, new.holidays, now)
