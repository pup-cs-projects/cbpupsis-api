"""Internal client for the grade_appeals domain: what other domains and apps call."""

from __future__ import annotations

from cbpupsis_shared.domains.grade_appeals.schemas import (
    GradeAppealDecision,
    GradeAppealDecisionRead,
    GradeAppealEscalationResult,
    GradeAppealEvidence,
    GradeAppealPage,
    GradeAppealRead,
    GradeAppealReviewRead,
)
from cbpupsis_shared.domains.grade_appeals.service import (
    decide_escalated_appeal,
    decide_faculty_appeal,
    escalate_overdue_appeals,
    file_appeal,
    get_admin_appeal_evidence,
    get_faculty_appeal_evidence,
    get_student_appeal,
    list_admin_appeals,
    list_faculty_appeals,
    list_student_appeals,
)

__all__ = [
    "GradeAppealDecision",
    "GradeAppealDecisionRead",
    "GradeAppealEscalationResult",
    "GradeAppealEvidence",
    "GradeAppealPage",
    "GradeAppealRead",
    "GradeAppealReviewRead",
    "decide_escalated_appeal",
    "decide_faculty_appeal",
    "escalate_overdue_appeals",
    "file_appeal",
    "get_admin_appeal_evidence",
    "get_faculty_appeal_evidence",
    "get_student_appeal",
    "list_admin_appeals",
    "list_faculty_appeals",
    "list_student_appeals",
]
