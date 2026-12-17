"""SQLAlchemy models for the shift_requests domain."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from cbpupsis_database.base import Base, TimestampMixin, UUIDMixin

STATE_MAX_LENGTH = 30
DECISION_STEP_MAX_LENGTH = 30


_OPEN_STATE_FILTER = (
    "state IN ('PENDING_RELEASE', 'PENDING_ACCEPTANCE', 'PENDING_REGISTRAR')"
)


class ShiftRequest(UUIDMixin, TimestampMixin, Base):
    """Student request to shift to another degree program across three steps."""

    __tablename__ = "shift_requests"

    # Cross-domain references are stored as bare UUIDs without foreign keys.
    student_id: Mapped[uuid.UUID] = mapped_column(index=True)
    current_program_id: Mapped[uuid.UUID] = mapped_column(index=True)
    target_program_id: Mapped[uuid.UUID] = mapped_column(index=True)
    previous_curriculum_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    target_curriculum_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    effective_term_id: Mapped[uuid.UUID | None] = mapped_column(default=None)

    reason: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(
        String(STATE_MAX_LENGTH),
        default="PENDING_RELEASE",
        server_default="PENDING_RELEASE",
        index=True,
    )

    released_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    release_remarks: Mapped[str | None] = mapped_column(Text, default=None)

    accepted_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    acceptance_remarks: Mapped[str | None] = mapped_column(Text, default=None)

    applied_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    apply_remarks: Mapped[str | None] = mapped_column(Text, default=None)

    rejected_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    rejected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    rejected_step: Mapped[str | None] = mapped_column(
        String(DECISION_STEP_MAX_LENGTH), default=None
    )
    rejection_remarks: Mapped[str | None] = mapped_column(Text, default=None)

    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    __table_args__ = (
        Index(
            "uq_shift_requests_open_student",
            "student_id",
            unique=True,
            postgresql_where=sa.text(_OPEN_STATE_FILTER),
            sqlite_where=sa.text(_OPEN_STATE_FILTER),
        ),
    )
