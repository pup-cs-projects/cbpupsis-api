"""Academic calendar permission, periods, audit actions, and time zone."""

from __future__ import annotations

from datetime import time, timedelta, timezone
from enum import StrEnum

#: Registrar only (BR-ENRL-002): create, edit, and extend a term's calendar.
MANAGE_ACADEMIC_CALENDAR = "ManageAcademicCalendar"
#: The policy bundling it, attached to the Registrar group and position.
ACADEMIC_CALENDAR_ADMIN_POLICY = "AcademicCalendarAdmin"

TERM_CREATED_ACTION = "academic_calendar.term_created"
TERM_UPDATED_ACTION = "academic_calendar.term_updated"
PERIOD_EXTENDED_ACTION = "academic_calendar.period_extended"
AUDIT_TARGET_TYPE = "academic_term"

#: Philippine time has no daylight saving, so a fixed offset is exact.
MANILA = timezone(timedelta(hours=8), "Asia/Manila")
#: A period opens at the first second of its start date and stays open through
#: the last second of its end date, both in Philippine time.
DAY_OPENS = time(0, 0, 0)
DAY_CLOSES = time(23, 59, 59)


class EnrollmentPeriodType(StrEnum):
    """The three enrollment periods, in the order they must run."""

    EARLY = "EARLY"
    REGULAR = "REGULAR"
    LATE = "LATE"


class CalendarPeriod(StrEnum):
    """Every period whose end an extension can move."""

    EARLY = "EARLY"
    REGULAR = "REGULAR"
    LATE = "LATE"
    ADD_DROP = "ADD_DROP"
    GRADE_SUBMISSION = "GRADE_SUBMISSION"
