"""Internal client for the faculty evaluation domain.

The student, faculty and admin apps use this rather than ``service.py``.
"""

from cbpupsis_shared.domains.evaluations.schemas import (
    EvaluationResultPage,
    EvaluationSubmit,
    EvaluationSubmitted,
    SectionEvaluationResult,
    StudentEvaluationList,
)
from cbpupsis_shared.domains.evaluations.service import (
    admin_results,
    faculty_section_results,
    list_student_evaluations,
    notify_open_periods,
    submit_evaluation,
)

__all__ = [
    "EvaluationResultPage",
    "EvaluationSubmit",
    "EvaluationSubmitted",
    "SectionEvaluationResult",
    "StudentEvaluationList",
    "admin_results",
    "faculty_section_results",
    "list_student_evaluations",
    "notify_open_periods",
    "submit_evaluation",
]
