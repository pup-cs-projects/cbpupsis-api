"""Domain errors for academic standing evaluation and appeals."""

from __future__ import annotations

from cbpupsis_core.exceptions import AppError, ConflictError, ValidationError


class AcademicStandingError(AppError):
    """Base class for academic standing and standing-appeal errors."""


class StandingAppealNotAllowedError(ConflictError, AcademicStandingError):
    code = "ACAD_APPEAL_NOT_ALLOWED"

    def __init__(
        self,
        detail: str = (
            "Only Warning Level 2, Probation, College Dropping, or University "
            "Dismissal can be appealed."
        ),
    ) -> None:
        super().__init__(detail)


class StandingAppealAlreadyOpenError(ConflictError, AcademicStandingError):
    code = "ACAD_APPEAL_ALREADY_OPEN"

    def __init__(
        self,
        detail: str = "An open standing appeal already exists for this term.",
    ) -> None:
        super().__init__(detail)


class StandingDecisionRemarksRequiredError(ValidationError, AcademicStandingError):
    code = "DECISION_REMARKS_REQUIRED"

    def __init__(
        self,
        detail: str = "Remarks are required when deciding a standing appeal.",
    ) -> None:
        super().__init__(detail)


class StandingAppealAlreadyDecidedError(ConflictError, AcademicStandingError):
    code = "REQUEST_ALREADY_DECIDED"

    def __init__(
        self,
        detail: str = "This standing appeal has already been decided.",
    ) -> None:
        super().__init__(detail)


class StandingAppealValidationError(ValidationError, AcademicStandingError):
    code = "VALIDATION_ERROR"
