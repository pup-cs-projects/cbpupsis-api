"""Pydantic request and response schemas for shift requests."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class ShiftRequestCreate(BaseModel):
    """Payload to file a program shift request."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    target_program_code: str = Field(
        min_length=1,
        max_length=20,
        validation_alias=AliasChoices("targetProgramCode", "target_program_code"),
    )
    reason: str = Field(min_length=1, max_length=2000)


class ShiftTargetProgramRead(BaseModel):
    """An active program the signed-in student may name as a shift target."""

    model_config = ConfigDict(populate_by_name=True)

    id: uuid.UUID
    code: str = Field(description="Program code to send as targetProgramCode.")
    name: str
    department: str
    college: str | None = Field(
        default=None, description="Owning college, or null when not recorded."
    )


class ShiftRequestDecision(BaseModel):
    """Payload to record a release, acceptance, application, or rejection."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    decision: Literal["RELEASE", "ACCEPT", "APPLY", "REJECT"]
    remarks: str | None = Field(default=None, max_length=2000)


class ShiftRequestRead(BaseModel):
    """Canonical representation of a student shift request."""

    model_config = ConfigDict(populate_by_name=True)

    id: uuid.UUID
    request_id: uuid.UUID = Field(serialization_alias="requestId")
    student_id: uuid.UUID = Field(serialization_alias="studentId")
    student_number: str | None = Field(
        default=None, serialization_alias="studentNumber"
    )
    student_name: str | None = Field(default=None, serialization_alias="studentName")

    current_program_id: uuid.UUID = Field(serialization_alias="currentProgramId")
    current_program_code: str | None = Field(
        default=None, serialization_alias="currentProgramCode"
    )
    current_program_name: str | None = Field(
        default=None, serialization_alias="currentProgramName"
    )
    current_department: str | None = Field(
        default=None, serialization_alias="currentDepartment"
    )
    current_college: str | None = Field(
        default=None, serialization_alias="currentCollege"
    )

    target_program_id: uuid.UUID = Field(serialization_alias="targetProgramId")
    target_program_code: str | None = Field(
        default=None, serialization_alias="targetProgramCode"
    )
    target_program_name: str | None = Field(
        default=None, serialization_alias="targetProgramName"
    )
    target_department: str | None = Field(
        default=None, serialization_alias="targetDepartment"
    )
    target_college: str | None = Field(
        default=None, serialization_alias="targetCollege"
    )

    previous_curriculum_id: uuid.UUID | None = Field(
        default=None, serialization_alias="previousCurriculumId"
    )
    target_curriculum_id: uuid.UUID | None = Field(
        default=None, serialization_alias="targetCurriculumId"
    )
    effective_term_id: uuid.UUID | None = Field(
        default=None, serialization_alias="effectiveTermId"
    )

    reason: str
    state: str
    remarks: str | None = None

    released_by: uuid.UUID | None = Field(
        default=None, serialization_alias="releasedBy"
    )
    released_at: datetime | None = Field(default=None, serialization_alias="releasedAt")
    release_remarks: str | None = Field(
        default=None, serialization_alias="releaseRemarks"
    )

    accepted_by: uuid.UUID | None = Field(
        default=None, serialization_alias="acceptedBy"
    )
    accepted_at: datetime | None = Field(default=None, serialization_alias="acceptedAt")
    acceptance_remarks: str | None = Field(
        default=None, serialization_alias="acceptanceRemarks"
    )

    applied_by: uuid.UUID | None = Field(default=None, serialization_alias="appliedBy")
    applied_at: datetime | None = Field(default=None, serialization_alias="appliedAt")
    apply_remarks: str | None = Field(default=None, serialization_alias="applyRemarks")

    rejected_by: uuid.UUID | None = Field(
        default=None, serialization_alias="rejectedBy"
    )
    rejected_at: datetime | None = Field(default=None, serialization_alias="rejectedAt")
    rejected_step: str | None = Field(default=None, serialization_alias="rejectedStep")
    rejection_remarks: str | None = Field(
        default=None, serialization_alias="rejectionRemarks"
    )

    version: int
    created_at: datetime = Field(serialization_alias="createdAt")
    updated_at: datetime = Field(serialization_alias="updatedAt")
