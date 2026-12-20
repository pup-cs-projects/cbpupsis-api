"""Pydantic schemas (DTOs) for the student dashboard domain."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from cbpupsis_shared.domains.academics.schemas import (
    AcademicEventRead,
    AcademicPeriodRead,
    AcademicTermRead,
)
from cbpupsis_shared.domains.announcements.schemas import AnnouncementRead
from cbpupsis_shared.domains.audit.schemas import StudentRecentActivityRead
from cbpupsis_shared.domains.billing.schemas import HoldRead
from cbpupsis_shared.domains.enrollment.schemas import EnrollmentSummaryRead
from cbpupsis_shared.domains.grading.schemas import ScholasticStandingRead


class StudentIdentityRead(BaseModel):
    """The authenticated student's identity block."""

    model_config = ConfigDict(from_attributes=True)

    student_number: str
    name: str
    programme: str | None = None
    year_level: int | None = None
    enrollment_status: str
    avatar_url: str | None = None


class EmptyStatesRead(BaseModel):
    """Why a panel that loaded has nothing to show; null when it has."""

    model_config = ConfigDict(from_attributes=True)

    announcements: str | None = None
    events: str | None = None
    recent_activity: str | None = None
    current_term: str | None = Field(
        default=None, description="Set when no academic term exists."
    )
    enrollment: str | None = Field(
        default=None,
        description="Set when there is no term or no prescribed load on record.",
    )


class StudentDashboardData(BaseModel):
    """Aggregated sections of the student landing dashboard.

    A section that could not be read is null, or an empty list for the list
    panels whose emptiness claims nothing, and is named in ``panel_errors``.
    """

    model_config = ConfigDict(from_attributes=True)

    student: StudentIdentityRead | None
    current_term: AcademicTermRead | None
    holds: list[HoldRead] | None = Field(
        description="Null when the holds could not be read, never an empty list."
    )
    standing: ScholasticStandingRead | None
    enrollment: EnrollmentSummaryRead | None
    periods: list[AcademicPeriodRead] = Field(default_factory=list)
    announcements: list[AnnouncementRead] = Field(default_factory=list)
    events: list[AcademicEventRead] = Field(default_factory=list)
    recent_activity: list[StudentRecentActivityRead] = Field(default_factory=list)
    empty_states: EmptyStatesRead
    panel_errors: dict[str, str] = Field(
        default_factory=dict,
        description="Panel name to plain message, only for panels that failed.",
    )


class StudentDashboardResponse(BaseModel):
    """Root response envelope for the dashboard."""

    status: str = "success"
    data: StudentDashboardData
