"""Petition kinds, the status and step vocabulary, and the permission."""

from __future__ import annotations

READ_OWN_PETITION = "ReadOwnPetition"

KIND_ADD_DROP = "ADD_DROP"
KIND_OVERLOAD = "OVERLOAD"
KIND_WAIVER = "WAIVER"
KIND_GRADE_APPEAL = "GRADE_APPEAL"
KIND_STANDING_APPEAL = "STANDING_APPEAL"

#: Status shown for every kind (AC-FORM-003.1). Each owning domain's own state
#: is mapped onto these by its source in ``sources.py``.
STATUS_SUBMITTED = "SUBMITTED"
STATUS_PENDING_REVIEW = "PENDING_REVIEW"
STATUS_APPROVED = "APPROVED"
STATUS_REJECTED = "REJECTED"
STATUSES: tuple[str, ...] = (
    STATUS_SUBMITTED,
    STATUS_PENDING_REVIEW,
    STATUS_APPROVED,
    STATUS_REJECTED,
)

#: Route steps a pending request can sit at (AC-FORM-003.3). Names the office,
#: never the reviewer.
STEPS: tuple[str, ...] = (
    "PENDING_FACULTY",
    "PENDING_CHAIR",
    "PENDING_DEAN",
    "PENDING_VPAA",
)

MAX_LIMIT = 50
DEFAULT_LIMIT = 20
