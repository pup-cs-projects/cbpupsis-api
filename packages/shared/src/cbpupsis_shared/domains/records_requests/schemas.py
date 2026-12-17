"""Pydantic DTOs for records requests (US-FORM-005)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from cbpupsis_shared.domains.records_requests.constants import (
    PURPOSE_MAX_LENGTH,
    REMARKS_MAX_LENGTH,
)

RequestType = Literal["TRANSCRIPT", "HONORABLE_DISMISSAL"]
RequestState = Literal["PENDING_CLEARANCE", "ISSUED", "REJECTED"]
RequestDecision = Literal["ISSUE", "REJECT"]
NonblankPurpose = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=PURPOSE_MAX_LENGTH
    ),
]


class _CamelDTO(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


class RecordsRequestCreate(BaseModel):
    """Payload to file a student transcript or honorable dismissal request."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    type: RequestType
    purpose: NonblankPurpose


class RecordsRequestDecision(BaseModel):
    """Registrar decision payload for issuing or rejecting a records request."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: RequestDecision
    remarks: str | None = Field(default=None, max_length=REMARKS_MAX_LENGTH)


class RecordsRequestRead(_CamelDTO):
    """Student-facing records request representation."""

    request_id: uuid.UUID
    student_id: uuid.UUID
    type: RequestType
    purpose: str
    state: RequestState
    remarks: str | None = None
    verification_code: str | None = None
    issued_at: datetime | None = None
    decided_at: datetime | None = None
    created_at: datetime


class AdminRecordsRequestRead(RecordsRequestRead):
    """Admin-facing records request with student scope fields."""

    student_number: str
    student_name: str
    program_code: str
    department: str
    college: str | None = None
    decided_by: uuid.UUID | None = None


class RecordsVerificationRead(_CamelDTO):
    """Public verification: only document type, student name, and issue date."""

    type: RequestType
    student_name: str
    issued_at: datetime
