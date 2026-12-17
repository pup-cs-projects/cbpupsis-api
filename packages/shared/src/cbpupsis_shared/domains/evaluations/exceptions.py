"""Errors the faculty evaluation domain raises."""

from __future__ import annotations

from datetime import datetime

from cbpupsis_core.exceptions import AppError, ConflictError, ForbiddenError


class EvaluationError(AppError):
    """Base class for faculty evaluation errors."""


class EvaluationAlreadySubmittedError(EvaluationError, ConflictError):
    """The student already evaluated this section (HTTP 409)."""

    code = "EVALUATION_ALREADY_SUBMITTED"

    def __init__(self) -> None:
        super().__init__("You already evaluated this section.")


class EvaluationPeriodClosedError(EvaluationError, ForbiddenError):
    """No evaluation period for the section's term is open now (HTTP 403).

    ``opensAt`` and ``closesAt`` name the period that applies, or are null when
    the term has none configured.
    """

    code = "EVALUATION_PERIOD_CLOSED"

    def __init__(self, opens_at: datetime | None, closes_at: datetime | None) -> None:
        super().__init__(
            "The faculty evaluation period is closed.",
            response_fields={"opensAt": opens_at, "closesAt": closes_at},
        )
