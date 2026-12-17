"""Domain errors for the academic calendar."""

from __future__ import annotations

from cbpupsis_core.exceptions import AppError, ConflictError, ValidationError


class AcademicCalendarError(AppError):
    """Base class for academic calendar errors."""


class CalendarDatesOutOfOrderError(ValidationError, AcademicCalendarError):
    """Two dates break the required order; ``details.fields`` names both."""

    code = "CALENDAR_DATES_OUT_OF_ORDER"

    def __init__(self, first: str, second: str, detail: str | None = None) -> None:
        super().__init__(
            detail or f"{second} must come after {first}.",
            response_fields={"details": {"fields": [first, second]}},
        )


class CalendarPeriodClosedError(ConflictError, AcademicCalendarError):
    """A period that has already ended cannot be rewritten."""

    code = "CALENDAR_PERIOD_CLOSED"

    def __init__(self, period: str) -> None:
        super().__init__(
            f"The {period} period has already ended and cannot be changed.",
            response_fields={"details": {"period": period}},
        )


class CalendarTermAlreadyExistsError(ConflictError, AcademicCalendarError):
    """A term with the same academic year and semester is already stored."""

    code = "CALENDAR_TERM_ALREADY_EXISTS"

    def __init__(self) -> None:
        super().__init__("A term for this academic year and semester already exists.")


class CalendarValidationError(ValidationError, AcademicCalendarError):
    """A rule the schema cannot see, such as a blank extension reason."""

    code = "VALIDATION_ERROR"

    def __init__(self, detail: str, field: str) -> None:
        super().__init__(detail, response_fields={"details": {"fields": [field]}})
