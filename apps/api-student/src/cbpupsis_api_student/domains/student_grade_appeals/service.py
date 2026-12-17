"""Student facade over the shared grade appeal owner."""

from cbpupsis_shared.domains.grade_appeals.client import (
    file_appeal,
    get_student_appeal,
)

__all__ = ["file_appeal", "get_student_appeal"]
