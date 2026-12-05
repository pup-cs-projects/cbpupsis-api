"""SQLAlchemy models for anonymous faculty evaluations (US-FORM-001).

Two tables keep a student apart from their answers (AC-FORM-001.3):

- ``faculty_evaluations`` holds the answers: the section, the ratings, the
  optional comment, and the day it was submitted. No student column, no exact
  time, and a random (not time-ordered) key, so neither a column nor the row
  order can point back at who submitted it.
- ``faculty_evaluation_tags`` holds only the "already evaluated" mark: which
  student evaluated which section in which period. No ratings, no comment, and
  no timestamp that could be matched against an answer.

Nothing joins the two: they share only the section id, and a section has many
answers and many marks.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from cbpupsis_database.base import Base, UUIDMixin

JSON_TYPE = postgresql.JSONB(astext_type=Text()).with_variant(JSON(), "sqlite")


class FacultyEvaluationPeriod(UUIDMixin, Base):
    """Window during which students evaluate the faculty of one academic term."""

    __tablename__ = "faculty_evaluation_periods"

    academic_term_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_terms.id", ondelete="CASCADE")
    )
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )


class FacultyEvaluation(UUIDMixin, Base):
    """One anonymous set of answers: section, ratings, comment, and the day."""

    __tablename__ = "faculty_evaluations"

    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("course_sections.id", ondelete="CASCADE")
    )
    ratings: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE)
    comments: Mapped[str | None] = mapped_column(Text, default=None)
    submitted_on: Mapped[date] = mapped_column(Date)

    __table_args__ = (Index("idx_fk_faculty_evaluations_section_id", "section_id"),)


class FacultyEvaluationTag(UUIDMixin, Base):
    """The "already evaluated" mark: one per student per section, no answers."""

    __tablename__ = "faculty_evaluation_tags"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("course_sections.id", ondelete="CASCADE")
    )
    evaluation_period_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("faculty_evaluation_periods.id", ondelete="CASCADE")
    )
    has_submitted: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    __table_args__ = (
        UniqueConstraint(
            "student_id", "section_id", name="uq_faculty_eval_tag_student_section"
        ),
    )
