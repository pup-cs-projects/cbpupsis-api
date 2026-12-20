"""Admin facade over the shared grade appeal owner."""

from cbpupsis_shared.domains.grade_appeals.client import (
    decide_escalated_appeal,
    get_admin_appeal_evidence,
    list_admin_appeals,
)

__all__ = [
    "decide_escalated_appeal",
    "get_admin_appeal_evidence",
    "list_admin_appeals",
]
