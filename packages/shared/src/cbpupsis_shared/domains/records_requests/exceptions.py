"""Domain exceptions for records requests (US-FORM-005)."""

from __future__ import annotations

from typing import Any

from cbpupsis_core.exceptions import (
    AppError,
    ConflictError,
    ValidationError,
)


class RecordsClearanceIncompleteError(ConflictError):
    """Raised when issuing a record while the student has one or more open holds."""

    code = "RECORDS_CLEARANCE_INCOMPLETE"

    def __init__(self, holds: list[dict[str, Any]]) -> None:
        super().__init__(
            "Cannot issue document while student has open clearance holds.",
            response_fields={"details": {"holds": holds}},
        )


class RecordsDecisionRemarksRequiredError(ValidationError):
    """Raised when rejecting a records request without non-blank remarks."""

    code = "DECISION_REMARKS_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Remarks are required when rejecting a records request.")


class RecordsRequestAlreadyDecidedError(ConflictError):
    """Raised when acting on a records request that is no longer pending clearance."""

    code = "REQUEST_ALREADY_DECIDED"

    def __init__(self) -> None:
        super().__init__("This records request has already been decided.")


class RecordsDocumentNotIssuedError(ConflictError):
    """Raised when downloading the PDF of an unissued records request."""

    code = "RECORDS_DOCUMENT_NOT_ISSUED"

    def __init__(self) -> None:
        super().__init__("Document has not been issued for this request.")


class RecordsDocumentUnavailableError(AppError):
    """Raised when the transcript or honorable dismissal PDF cannot be rendered."""

    status_code = 503
    code = "RECORDS_DOCUMENT_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__("Unable to generate the requested official document.")
