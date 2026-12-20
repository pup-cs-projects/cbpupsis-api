"""Domain errors and stable HTTP error contracts for shift requests."""

from __future__ import annotations

import uuid

from cbpupsis_core.exceptions import ConflictError, ValidationError


class ShiftHoldOpenError(ConflictError):
    """Raised when a student with any unresolved hold attempts to file a shift."""

    code = "SHIFT_HOLD_OPEN"

    def __init__(self, holds: list[dict[str, object]]) -> None:
        hold_labels = ", ".join(str(h.get("office") or h.get("type")) for h in holds)
        super().__init__(
            f"Resolve your open holds ({hold_labels}) before requesting a shift.",
            response_fields={"details": {"holds": holds}},
        )


class ShiftRequestAlreadyOpenError(ConflictError):
    """Raised when a student already has an open shift request."""

    code = "SHIFT_REQUEST_ALREADY_OPEN"

    def __init__(self, *, request_id: uuid.UUID, state: str) -> None:
        super().__init__(
            "You already have an open shift request.",
            response_fields={
                "details": {
                    "requestId": str(request_id),
                    "state": state,
                }
            },
        )


class ApprovalOutOfOrderError(ConflictError):
    """Raised when a decision is attempted at the wrong workflow step or role."""

    code = "APPROVAL_OUT_OF_ORDER"

    def __init__(self, detail: str = "This shift request is not at your step.") -> None:
        super().__init__(detail)


class RequestAlreadyDecidedError(ConflictError):
    """Raised when a decision is attempted on an already finalized shift request."""

    code = "REQUEST_ALREADY_DECIDED"

    def __init__(
        self, detail: str = "This shift request has already been decided."
    ) -> None:
        super().__init__(detail)


class ShiftTargetCurriculumMissingError(ConflictError):
    """Raised when APPLY finds no active curriculum in the target program."""

    code = "SHIFT_TARGET_CURRICULUM_MISSING"

    def __init__(self, program_code: str) -> None:
        super().__init__(
            f"{program_code} has no active curriculum yet. Publish one for the "
            "program, then apply this shift request.",
            response_fields={"details": {"targetProgramCode": program_code}},
        )


class DecisionRemarksRequiredError(ValidationError):
    """Raised when a rejection is submitted without non-blank remarks."""

    code = "DECISION_REMARKS_REQUIRED"

    def __init__(
        self, detail: str = "Remarks are required when rejecting a shift request."
    ) -> None:
        super().__init__(detail)
