"""Contracts for faculty evaluations, shared by the student, faculty and admin apps.

No schema here carries a student id: the results contracts are built only from
the answers table, which has none (AC-FORM-001.5).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from pydantic.alias_generators import to_camel

from cbpupsis_shared.domains.evaluations.constants import (
    COMMENT_MAX_LENGTH,
    QUESTION_IDS,
    RATING_MAX,
    RATING_MIN,
)


class EvaluationDTO(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, from_attributes=True
    )


class EvaluationQuestion(EvaluationDTO):
    """One question of the form; ``ratings`` in a submission are keyed by ``id``."""

    id: str
    text: str


class RatingScale(EvaluationDTO):
    min: int = RATING_MIN
    max: int = RATING_MAX


class EvaluationPeriodRead(EvaluationDTO):
    """The evaluation period that applies to the listed sections."""

    id: uuid.UUID
    academic_term_id: uuid.UUID
    opens_at: datetime
    closes_at: datetime
    is_open: bool


class EvaluableSection(EvaluationDTO):
    """One enrolled section of the period's term (AC-FORM-001.1)."""

    section_id: uuid.UUID
    section_name: str
    course_code: str | None = None
    course_title: str | None = None
    instructor_name: str | None = None
    evaluated: bool


class StudentEvaluationList(EvaluationDTO):
    """The caller's sections for the current evaluation period.

    ``period`` is the open period, else the next one, else the last one; null
    when none is configured, and then ``sections`` is empty.
    """

    period: EvaluationPeriodRead | None
    questions: list[EvaluationQuestion]
    scale: RatingScale = Field(default_factory=RatingScale)
    sections: list[EvaluableSection]


class EvaluationSubmit(EvaluationDTO):
    """One evaluation: a rating for every question and an optional comment."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid"
    )

    section_id: uuid.UUID
    ratings: dict[str, StrictInt] = Field(
        description="A rating from 1 to 5 for every question id, and nothing else."
    )
    comment: str | None = Field(default=None, max_length=COMMENT_MAX_LENGTH)

    @field_validator("ratings")
    @classmethod
    def every_question_rated(cls, value: dict[str, int]) -> dict[str, int]:
        if set(value) != set(QUESTION_IDS):
            raise ValueError("Rate every question, and only the listed questions.")
        if any(not RATING_MIN <= rating <= RATING_MAX for rating in value.values()):
            raise ValueError(f"Each rating is from {RATING_MIN} to {RATING_MAX}.")
        return {question_id: value[question_id] for question_id in QUESTION_IDS}

    @field_validator("comment")
    @classmethod
    def trim_comment(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


class EvaluationSubmitted(EvaluationDTO):
    """Accepted (AC-FORM-001.2). No answer id is returned to the student."""

    section_id: uuid.UUID
    evaluated: Literal[True] = True


class QuestionResult(EvaluationDTO):
    """Totals for one question: how many answers gave each rating."""

    question_id: str
    text: str
    counts: dict[str, int] = Field(
        description='Answers per rating, keyed "1" to "5"; every key is present.'
    )
    average: float


class SectionEvaluationResult(EvaluationDTO):
    """Anonymous results for one section (AC-FORM-001.5, AC-FORM-001.8).

    Below ``minimumResponses`` answers, ``insufficientResponses`` is true and
    ``questions`` and ``comments`` are empty.
    """

    section_id: uuid.UUID
    section_name: str
    academic_term_id: uuid.UUID
    course_code: str | None = None
    course_title: str | None = None
    instructor_name: str | None = None
    response_count: int
    minimum_responses: int
    insufficient_responses: bool
    questions: list[QuestionResult]
    comments: list[str] = Field(description="Shuffled on every read; never named.")


class EvaluationResultPage(EvaluationDTO):
    items: list[SectionEvaluationResult]
    total: int
    limit: int
    offset: int
