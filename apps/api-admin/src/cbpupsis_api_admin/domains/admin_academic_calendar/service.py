"""Admin calendar operations delegate to the shared academic calendar rules."""

from cbpupsis_shared.domains.academic_calendar.service import (
    create_term,
    extend_period,
    list_terms,
    update_term,
)

__all__ = ["create_term", "extend_period", "list_terms", "update_term"]
