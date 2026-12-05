"""Student facade over the shared faculty evaluation owner."""

from cbpupsis_shared.domains.evaluations.client import (
    list_student_evaluations,
    submit_evaluation,
)

__all__ = ["list_student_evaluations", "submit_evaluation"]
