"""Grade appeal permissions, statuses, limits, audit actions, and events."""

from __future__ import annotations

CREATE_GRADE_APPEAL = "CreateGradeAppeal"
DECIDE_GRADE_APPEAL = "DecideGradeAppeal"
READ_GRADE_APPEAL = "ReadGradeAppeal"
DECIDE_ESCALATED_GRADE_APPEAL = "DecideEscalatedGradeAppeal"

STATUS_PENDING_FACULTY = "PENDING_FACULTY"
STATUS_PENDING_CHAIR = "PENDING_CHAIR"
STATUS_APPROVED = "APPROVED"
STATUS_REJECTED = "REJECTED"
OPEN_STATUSES: frozenset[str] = frozenset(
    {STATUS_PENDING_FACULTY, STATUS_PENDING_CHAIR}
)
STATUSES: tuple[str, ...] = (
    STATUS_PENDING_FACULTY,
    STATUS_PENDING_CHAIR,
    STATUS_APPROVED,
    STATUS_REJECTED,
)

DECISION_APPROVE = "APPROVE"
DECISION_REJECT = "REJECT"

#: Evidence limit from AC-FORM-002.4: one PDF, JPEG, or PNG up to 5 MB.
MAX_EVIDENCE_BYTES = 5 * 1024 * 1024
ACCEPTED_EVIDENCE_TYPES: tuple[str, ...] = (
    "application/pdf",
    "image/jpeg",
    "image/png",
)
#: The download's file extension for each stored content type.
EVIDENCE_EXTENSIONS: dict[str, str] = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
}
MAX_REASON_LENGTH = 4000
MAX_REMARKS_LENGTH = 4000

#: AC-FORM-002.7: calendar days (Asia/Manila) of no faculty action before the
#: daily job sends an appeal to the Department Chair.
ESCALATION_DAYS = 14

GRADE_APPEAL_FILED_ACTION = "grade_appeals.filed"
GRADE_APPEAL_DECIDED_ACTION = "grade_appeals.decided"
GRADE_APPEAL_ESCALATED_ACTION = "grade_appeals.escalated"

GRADE_APPEAL_DECIDED_EVENT = "grade_appeals.decided"
GRADE_APPEAL_ESCALATED_EVENT = "grade_appeals.escalated"
GRADE_APPEAL_CORRECTION_REQUIRED_EVENT = "grade_appeals.correction_required"

#: AC-FORM-002.8: an approval never changes the mark; this tells the faculty
#: member what to do next.
CORRECTION_OF_ENTRY_NOTICE = (
    "Approving a grade appeal does not change the mark. File a Correction of "
    "Entry for this student's grade to change it."
)
