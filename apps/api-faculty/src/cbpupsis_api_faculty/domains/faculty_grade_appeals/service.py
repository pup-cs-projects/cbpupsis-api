"""Faculty facade over the shared grade appeal owner."""

from cbpupsis_shared.domains.grade_appeals.client import (
    decide_faculty_appeal,
    list_faculty_appeals,
)

__all__ = ["decide_faculty_appeal", "list_faculty_appeals"]
