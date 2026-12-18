"""Internal client for the shift_requests domain."""

from __future__ import annotations

from cbpupsis_shared.domains.shift_requests.schemas import (
    ShiftRequestCreate,
    ShiftRequestDecision,
    ShiftRequestRead,
    ShiftTargetProgramRead,
)
from cbpupsis_shared.domains.shift_requests.service import (
    decide_shift_request,
    file_shift_request,
    get_student_shift_request,
    list_admin_shift_requests,
    list_shift_target_programs,
    list_student_shift_requests,
)

__all__ = [
    "ShiftRequestCreate",
    "ShiftRequestDecision",
    "ShiftRequestRead",
    "ShiftTargetProgramRead",
    "decide_shift_request",
    "file_shift_request",
    "get_student_shift_request",
    "list_admin_shift_requests",
    "list_shift_target_programs",
    "list_student_shift_requests",
]
