"""Request and response bodies for the academic calendar (US-ACAD-003).

Dates go in and come out as Philippine calendar dates. Each end date covers the
whole day, through 23:59:59 Asia/Manila; ``startsAt`` and ``endsAt`` give the
exact instants, stored in UTC.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from cbpupsis_shared.domains.academic_calendar.constants import (
    CalendarPeriod,
    EnrollmentPeriodType,
)


def _alias(camel: str, snake: str) -> AliasChoices:
    return AliasChoices(camel, snake)


class EnrollmentPeriodInput(BaseModel):
    """One enrollment period; both dates are inclusive."""

    type: EnrollmentPeriodType
    start: date
    end: date


class HolidayInput(BaseModel):
    """One holiday; ``end`` is null for a single day."""

    name: str = Field(min_length=1, max_length=255)
    start: date
    end: date | None = None


class TermCalendarWrite(BaseModel):
    """A whole term calendar, sent on create (POST) and on edit (PUT)."""

    model_config = ConfigDict(populate_by_name=True)

    academic_year: str = Field(
        min_length=1,
        max_length=20,
        validation_alias=_alias("academicYear", "academic_year"),
        examples=["2026-2027"],
    )
    semester: str = Field(min_length=1, max_length=30, examples=["FIRST"])
    is_current: bool = Field(
        default=False,
        validation_alias=_alias("isCurrent", "is_current"),
        description="Mark this the current term; every other term is unmarked.",
    )
    term_start: date = Field(validation_alias=_alias("termStart", "term_start"))
    term_end: date = Field(validation_alias=_alias("termEnd", "term_end"))
    final_exams_start: date = Field(
        validation_alias=_alias("finalExamsStart", "final_exams_start")
    )
    enrollment_periods: list[EnrollmentPeriodInput] = Field(
        min_length=1,
        max_length=3,
        validation_alias=_alias("enrollmentPeriods", "enrollment_periods"),
        description="REGULAR is required; EARLY and LATE are optional.",
    )
    add_drop_deadline: date = Field(
        validation_alias=_alias("addDropDeadline", "add_drop_deadline")
    )
    grade_submission_deadline: date = Field(
        validation_alias=_alias("gradeSubmissionDeadline", "grade_submission_deadline")
    )
    holidays: list[HolidayInput] = Field(default_factory=list, max_length=200)


class PeriodExtensionWrite(BaseModel):
    """Move an open period's end date, for example after a typhoon suspension."""

    model_config = ConfigDict(populate_by_name=True)

    period: CalendarPeriod
    new_end: date = Field(validation_alias=_alias("newEnd", "new_end"))
    reason: str = Field(
        max_length=500, description="Why the period is extended. Must not be blank."
    )


class EnrollmentPeriodRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: EnrollmentPeriodType
    start: date
    end: date
    starts_at: datetime = Field(serialization_alias="startsAt")
    ends_at: datetime = Field(serialization_alias="endsAt")
    is_open: bool = Field(serialization_alias="isOpen")


class HolidayRead(BaseModel):
    name: str
    start: date
    end: date | None


class TermCalendarRead(BaseModel):
    """One term's calendar, as every reader and the Registrar see it."""

    model_config = ConfigDict(populate_by_name=True)

    term_id: uuid.UUID = Field(serialization_alias="termId")
    academic_year: str = Field(serialization_alias="academicYear")
    semester: str
    is_current: bool = Field(serialization_alias="isCurrent")
    term_start: date = Field(serialization_alias="termStart")
    term_end: date = Field(serialization_alias="termEnd")
    final_exams_start: date | None = Field(serialization_alias="finalExamsStart")
    enrollment_periods: list[EnrollmentPeriodRead] = Field(
        serialization_alias="enrollmentPeriods"
    )
    add_drop_deadline: date | None = Field(serialization_alias="addDropDeadline")
    add_drop_deadline_at: datetime | None = Field(
        serialization_alias="addDropDeadlineAt"
    )
    grade_submission_deadline: date | None = Field(
        serialization_alias="gradeSubmissionDeadline"
    )
    grade_submission_deadline_at: datetime | None = Field(
        serialization_alias="gradeSubmissionDeadlineAt"
    )
    holidays: list[HolidayRead] = Field(default_factory=list)


class CurrentCalendarRead(BaseModel):
    """The current and next term for any signed-in user."""

    current: TermCalendarRead | None
    next: TermCalendarRead | None


class TermCalendarList(BaseModel):
    items: list[TermCalendarRead]
    total: int
