"""Grade appeal contracts for the student, faculty, and admin facades."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

from cbpupsis_shared.domains.grade_appeals.constants import MAX_REMARKS_LENGTH

GradeAppealStatus = Literal["PENDING_FACULTY", "PENDING_CHAIR", "APPROVED", "REJECTED"]


class GradeAppealDTO(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


class GradeAppealRead(GradeAppealDTO):
    """One appeal as its student sees it. No reviewer name or id."""

    appeal_id: uuid.UUID
    section_id: uuid.UUID
    academic_term_id: uuid.UUID | None = None
    course_code: str | None = None
    course_title: str | None = None
    section_name: str | None = None
    posted_mark: str
    reason: str
    status: GradeAppealStatus
    remarks: str | None = None
    decided_at: datetime | None = None
    escalated_at: datetime | None = None
    filed_at: datetime
    evidence_content_type: str
    evidence_size: int
    #: True once approved: the mark changes only through a Correction of Entry.
    correction_of_entry_required: bool = False


class GradeAppealReviewRead(GradeAppealRead):
    """One appeal as its faculty member or an in-scope admin sees it."""

    student_id: uuid.UUID
    student_number: str | None = None
    student_name: str | None = None
    department: str | None = None
    college: str | None = None


class GradeAppealDecisionRead(GradeAppealReviewRead):
    """The decided appeal plus what the decider must do next, if anything."""

    notice: str | None = None


class GradeAppealPage(GradeAppealDTO):
    items: list[GradeAppealReviewRead]
    total: int
    limit: int
    offset: int


class GradeAppealDecision(GradeAppealDTO):
    """``APPROVE`` or ``REJECT``. A rejection needs nonblank remarks."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid"
    )

    decision: Literal["APPROVE", "REJECT"]
    remarks: str | None = Field(default=None, max_length=MAX_REMARKS_LENGTH)

    @field_validator("remarks")
    @classmethod
    def trim_remarks(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


@dataclass(frozen=True, slots=True)
class GradeAppealEvidence:
    """The evidence file as a download. Bytes, so it is never a JSON body."""

    content: bytes
    content_type: str
    filename: str


class GradeAppealEscalationResult(GradeAppealDTO):
    """What one run of the daily escalation job did."""

    escalated: int
    as_of: datetime
