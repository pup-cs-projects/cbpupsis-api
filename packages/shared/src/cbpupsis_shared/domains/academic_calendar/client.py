"""Internal client for the academic calendar: the windows every period check reads."""

from cbpupsis_shared.domains.academic_calendar.service import (
    add_drop_window,
    closes_at,
    current_and_next,
    enrollment_window,
    is_open,
    opens_at,
)

__all__ = [
    "add_drop_window",
    "closes_at",
    "current_and_next",
    "enrollment_window",
    "is_open",
    "opens_at",
]
