"""Pydantic DTOs for academic standing and standing appeals."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from cbpupsis_shared.domains.academic_standing.constants import StandingTier


class StandingRead(BaseModel):
    """Stored academic standing response returned to the signed-in student."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
    )

    standing: str
    unit_reduction: int
    deficiency_percentage: Decimal | None = None
    computed_at: datetime | None = None
    consequence: str
    appeal_available: bool = Field(
        default=False,
        description=(
            "True when the standing is restricting (Warning Level 2 or worse), "
            "no appeal for its term is open, and none was granted."
        ),
    )
    academic_term_id: uuid.UUID | None = None
    term: str | None = None


class StandingComputationRead(BaseModel):
    """Computed standing tier and deficiency percentage for one student and term."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
    )

    student_id: uuid.UUID
    academic_term_id: uuid.UUID
    standing: StandingTier
    unit_reduction: int
    deficiency_percentage: Decimal
    consequence: str
    prior_standing: str | None = None


class RecomputeStandingResult(BaseModel):
    """Summary of one term-wide standing recomputation run."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
    )

    academic_term_id: uuid.UUID
    processed: int
    tier_changes: int


class CreateStandingAppealRequest(BaseModel):
    """Student standing appeal submission body."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        json_schema_extra={
            "example": {
                "term": "2025-2026-First Semester",
                "reason": "Medical absence during finals week with supporting records.",
            }
        },
    )

    term: uuid.UUID | str = Field(
        validation_alias=AliasChoices("term", "academicTermId", "academic_term_id"),
        description="Academic term UUID or '<academicYear>-<semester>' label.",
    )
    reason: str = Field(min_length=1, max_length=2000)
    details: str | None = Field(default=None, max_length=4000)
    supporting_doc_url: str | None = Field(default=None, max_length=1000)


class StandingAppealRead(BaseModel):
    """Standing appeal representation for student and admin views."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
    )

    appeal_id: uuid.UUID
    student_id: uuid.UUID
    academic_term_id: uuid.UUID
    term: str
    current_standing: str
    reason: str
    state: Literal["PENDING_REVIEW", "GRANTED", "DENIED"]
    remarks: str | None = None
    reviewed_by: uuid.UUID | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    student_number: str | None = None
    student_name: str | None = None
    program_code: str | None = None
    department: str | None = None
    college: str | None = None


class DecideStandingAppealRequest(BaseModel):
    """College Dean decision payload on a standing appeal."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
    )

    decision: Literal["GRANT", "DENY"]
    remarks: str | None = Field(default=None, max_length=2000)
