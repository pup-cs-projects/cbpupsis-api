"""The admin calendar contract reuses the shared academic calendar DTOs."""

from cbpupsis_shared.domains.academic_calendar.schemas import (
    PeriodExtensionWrite,
    TermCalendarList,
    TermCalendarRead,
    TermCalendarWrite,
)

__all__ = [
    "PeriodExtensionWrite",
    "TermCalendarList",
    "TermCalendarRead",
    "TermCalendarWrite",
]
