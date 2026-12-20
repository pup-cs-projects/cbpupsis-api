"""Exceptions for the student dashboard domain."""

from __future__ import annotations

from cbpupsis_core.exceptions import AppError


class InvalidInputError(AppError):
    """A limit parameter is out of range or a parameter is malformed (HTTP 400)."""

    status_code = 400
    code = "INVALID_INPUT"

    def __init__(
        self, detail: str = "One or more query parameters contain invalid values."
    ) -> None:
        super().__init__(detail)


class StudentRecordMissingError(AppError):
    """The signed-in student has no student profile to read.

    Raised and caught inside the dashboard: every panel that needs the profile
    shows its own error instead of a made-up value.
    """

    def __init__(self) -> None:
        super().__init__("The student profile is missing.")


class PanelSourceUnavailableError(AppError):
    """Another panel this one is computed from could not be read."""

    def __init__(self) -> None:
        super().__init__("A panel this one depends on could not be read.")
