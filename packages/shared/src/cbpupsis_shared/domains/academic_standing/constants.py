"""Academic standing tiers, permissions, appeal states, and audit events."""

from __future__ import annotations

from enum import StrEnum

READ_ACADEMIC_STANDING = "ReadAcademicStanding"
CREATE_STANDING_APPEAL = "CreateStandingAppeal"
READ_STANDING_APPEAL = "ReadStandingAppeal"
DECIDE_STANDING_APPEAL = "DecideStandingAppeal"


class StandingTier(StrEnum):
    """Handbook Title 5 Section 12 scholastic standing tiers (no Suspension)."""

    GOOD = "Good Standing"
    WARNING_1 = "Warning Level 1"
    WARNING_2 = "Warning Level 2"
    PROBATION = "Probation"
    COLLEGE_DROPPING = "College Dropping"
    UNIVERSITY_DISMISSAL = "University Dismissal"


WARNING_TIERS: frozenset[StandingTier] = frozenset(
    {StandingTier.WARNING_1, StandingTier.WARNING_2}
)
BLOCKED_STANDING_TIERS: frozenset[str] = frozenset(
    {
        StandingTier.COLLEGE_DROPPING.value.upper(),
        StandingTier.UNIVERSITY_DISMISSAL.value.upper(),
    }
)
#: Only a restricting standing can be appealed; Good Standing and Warning Level 1
#: answer 409 ACAD_APPEAL_NOT_ALLOWED (US-ACAD-001 appeal rules).
APPEALABLE_STANDING_TIERS: frozenset[str] = frozenset(
    {
        StandingTier.WARNING_2.value,
        StandingTier.PROBATION.value,
        StandingTier.COLLEGE_DROPPING.value,
        StandingTier.UNIVERSITY_DISMISSAL.value,
    }
)
DEFICIENT_GRADES: frozenset[str] = frozenset({"5.00", "FAIL", "INC"})
ENROLLED_STATUSES: frozenset[str] = frozenset(
    {"enrolled", "enrolled_pending", "officially_enrolled"}
)

APPEAL_STATE_PENDING = "PENDING_REVIEW"
APPEAL_STATE_GRANTED = "GRANTED"
APPEAL_STATE_DENIED = "DENIED"

STANDING_TIER_CHANGED_ACTION = "academic_standing.tier_changed"
STANDING_APPEAL_FILED_ACTION = "academic_standing.appeal_filed"
STANDING_APPEAL_DECIDED_ACTION = "academic_standing.appeal_decided"
STANDING_APPEAL_DECIDED_EVENT = "academic_standing.appeal_decided"
#: Published by the term-close recompute when a student's tier changes to one
#: other than Good Standing (email template 10).
STANDING_EVALUATED_EVENT = "academic_standing.evaluated"

STANDING_APPEAL_GRANTED_CONSEQUENCE = (
    "Standing appeal granted. The unit reduction and enrollment block for this "
    "standing no longer apply."
)

STANDING_CONSEQUENCES: dict[StandingTier, str] = {
    StandingTier.GOOD: "No academic restrictions or unit reduction.",
    StandingTier.WARNING_1: (
        "Academic warning level 1. Maintain passing marks; no unit reduction."
    ),
    StandingTier.WARNING_2: (
        "Academic warning level 2. Maximum enrollment load reduced by 3 units."
    ),
    StandingTier.PROBATION: (
        "Academic probation. Maximum enrollment load reduced by 6 units."
    ),
    StandingTier.COLLEGE_DROPPING: (
        "College dropping. Enrollment is blocked pending an approved standing appeal."
    ),
    StandingTier.UNIVERSITY_DISMISSAL: (
        "University dismissal. Enrollment is blocked pending an approved "
        "standing appeal."
    ),
}
