"""SQLAlchemy models for stored academic standing and standing appeals."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from cbpupsis_database.base import Base, UUIDMixin


class AcademicStandingRecord(UUIDMixin, Base):
    """Term-close academic standing tier and deficiency record per student."""

    __tablename__ = "academic_standing"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    academic_term_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_terms.id", ondelete="CASCADE")
    )
    standing: Mapped[str] = mapped_column(
        String(50), default="Good Standing", server_default="Good Standing"
    )
    unit_reduction: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    deficiency_percentage: Mapped[Decimal] = mapped_column(
        Numeric(precision=5, scale=2),
        default=Decimal("0.00"),
        server_default="0.00",
    )
    consequence: Mapped[str] = mapped_column(Text)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "student_id",
            "academic_term_id",
            name="uq_academic_standing_student_term",
        ),
        Index(
            "idx_academic_standing_student_computed",
            "student_id",
            "computed_at",
        ),
        Index("idx_academic_standing_term", "academic_term_id"),
    )


class AcademicStandingAppeal(UUIDMixin, Base):
    """Student appeal against non-good academic standing."""

    __tablename__ = "academic_standing_appeals"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    academic_term_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_terms.id", ondelete="CASCADE")
    )
    current_standing: Mapped[str] = mapped_column(String(50))
    appeal_reason: Mapped[str] = mapped_column(String(100))
    details: Mapped[str] = mapped_column(Text)
    supporting_doc_url: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[str] = mapped_column(
        String(30), default="PENDING_REVIEW", server_default="PENDING_REVIEW"
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    review_notes: Mapped[str | None] = mapped_column(Text, default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index("idx_fk_standing_appeals_student_id", "student_id"),
        Index(
            "uq_standing_appeals_open_student_term",
            "student_id",
            "academic_term_id",
            unique=True,
            postgresql_where=sa.text("status = 'PENDING_REVIEW'"),
            sqlite_where=sa.text("status = 'PENDING_REVIEW'"),
        ),
    )
