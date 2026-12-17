"""SQLAlchemy model for student grade appeals (US-FORM-002)."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from cbpupsis_database.base import Base, UUIDMixin

#: Statuses that still wait for a decision. One open appeal per grade at a time.
OPEN_STATUS_SQL = "status IN ('PENDING_FACULTY', 'PENDING_CHAIR')"


class GradeAppeal(UUIDMixin, Base):
    """A student's appeal of one posted final grade, with one evidence file.

    The row snapshots what routing needs at filing: the faculty member of record,
    and the course's department and college for the Chair who takes it after
    escalation. Approving an appeal never touches ``student_grades``; the mark
    changes only through a Correction of Entry.
    """

    __tablename__ = "grade_appeals"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("course_sections.id", ondelete="RESTRICT")
    )
    grade_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("student_grades.id", ondelete="CASCADE")
    )
    faculty_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    department: Mapped[str | None] = mapped_column(String(100), default=None)
    college: Mapped[str | None] = mapped_column(String(100), default=None)
    posted_mark: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(Text)
    # Same transactional, private binary-storage pattern as grade_corrections.
    evidence_content: Mapped[bytes | None] = mapped_column(
        LargeBinary, default=None, deferred=True
    )
    evidence_content_type: Mapped[str] = mapped_column(String(32))
    evidence_size: Mapped[int] = mapped_column(Integer)
    evidence_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        String(30), default="PENDING_FACULTY", server_default="PENDING_FACULTY"
    )
    remarks: Mapped[str | None] = mapped_column(Text, default=None)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    escalated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index("idx_grade_appeals_student_id", "student_id"),
        Index("idx_grade_appeals_faculty_id", "faculty_id"),
        Index("idx_grade_appeals_status_created", "status", "created_at"),
        Index(
            "uq_grade_appeals_open_grade",
            "grade_id",
            unique=True,
            postgresql_where=sa.text(OPEN_STATUS_SQL),
            sqlite_where=sa.text(OPEN_STATUS_SQL),
        ),
    )
