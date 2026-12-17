"""Domain errors for grade appeals."""

from __future__ import annotations

import uuid

from cbpupsis_core.exceptions import AppError, ConflictError, ValidationError
from cbpupsis_shared.domains.grade_appeals.constants import (
    ACCEPTED_EVIDENCE_TYPES,
    MAX_EVIDENCE_BYTES,
)

_EVIDENCE_FIELDS = {
    "field": "file",
    "acceptedFormats": list(ACCEPTED_EVIDENCE_TYPES),
    "maxBytes": MAX_EVIDENCE_BYTES,
}


class GradeAppealError(AppError):
    """Base class for grade appeal errors."""


class EvidenceTooLargeError(GradeAppealError):
    status_code = 413
    code = "FILE_TOO_LARGE"

    def __init__(self) -> None:
        super().__init__(
            "The file must be at most 5 MB.", response_fields=dict(_EVIDENCE_FIELDS)
        )


class UnsupportedEvidenceError(GradeAppealError):
    status_code = 415
    code = "UNSUPPORTED_MEDIA_TYPE"

    def __init__(self) -> None:
        super().__init__(
            "The file must be a PDF, JPEG, or PNG up to 5 MB.",
            response_fields=dict(_EVIDENCE_FIELDS),
        )


class GradeAppealAlreadyOpenError(ConflictError, GradeAppealError):
    code = "GRADE_APPEAL_ALREADY_OPEN"

    def __init__(self, appeal_id: uuid.UUID | None = None) -> None:
        super().__init__(
            "An appeal for this grade is still open. Follow that appeal instead.",
            response_fields={"appealId": str(appeal_id) if appeal_id else None},
        )


class GradeAppealAlreadyDecidedError(ConflictError, GradeAppealError):
    code = "REQUEST_ALREADY_DECIDED"

    def __init__(
        self, detail: str = "This grade appeal is no longer waiting for your decision."
    ) -> None:
        super().__init__(detail)


class GradeAppealRemarksRequiredError(ValidationError, GradeAppealError):
    code = "DECISION_REMARKS_REQUIRED"

    def __init__(
        self, detail: str = "Remarks are required when rejecting a grade appeal."
    ) -> None:
        super().__init__(detail)


class GradeAppealValidationError(ValidationError, GradeAppealError):
    code = "VALIDATION_ERROR"
