"""Pydantic schemas for the admin reports domain."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class EnrollmentReportRow(BaseModel):
    """An aggregated group count in the enrollment statistics report."""

    model_config = ConfigDict(from_attributes=True)

    group: str
    count: int


class EnrollmentReportRead(BaseModel):
    """Enrollment report counts by group and total."""

    model_config = ConfigDict(from_attributes=True)

    rows: list[EnrollmentReportRow]
    total: int


class _CamelModel(BaseModel):
    """Serialised in camelCase, as every admin report field is."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class GradeDistributionSection(_CamelModel):
    """One section's mark counts. Groups under 5 students show no numbers."""

    section_id: uuid.UUID
    section_name: str
    count: int | None = Field(
        description="Students with a finalized mark; null when suppressed."
    )
    suppressed: bool = Field(
        description='True when the section has fewer than 5 students ("fewer than 5").'
    )
    counts: dict[str, int] | None = Field(
        description="Students per mark (1.00 to 5.00, INC, W, PASS, FAIL)."
    )
    mean: str | None = Field(
        description="Mean of the numeric marks (1.00 to 5.00), two decimals.",
        examples=["2.55"],
    )
    pass_rate: str | None = Field(
        description=(
            "Percent of graded students who passed (1.00 to 3.00 or PASS); "
            "INC and W count in the denominator. Two decimals."
        ),
        examples=["57.14"],
    )


class GradeDistributionReportRead(_CamelModel):
    """Grade distribution of one course in one term, per section (AC-RPT-002.1)."""

    term_id: uuid.UUID
    course_id: uuid.UUID
    course_code: str
    course_title: str
    marks: list[str]
    sections: list[GradeDistributionSection]


class StandingReportRow(_CamelModel):
    """Standing tier counts for one program and year level (AC-RPT-002.2)."""

    program_code: str
    program_name: str
    year_level: int
    count: int | None = Field(description="Students in the group; null if suppressed.")
    suppressed: bool
    tiers: dict[str, int] | None = Field(
        description=(
            "Students per tier: GOOD_STANDING, WARNING_L1, WARNING_L2, PROBATION, "
            "COLLEGE_DROPPING, UNIVERSITY_DISMISSAL. Null when suppressed."
        )
    )


class StandingReportRead(_CamelModel):
    """Stored academic standing counts for a term, in the caller's scope."""

    term_id: uuid.UUID
    program_code: str | None
    tiers: list[str]
    rows: list[StandingReportRow]


class RetentionTermRow(_CamelModel):
    """How many of the cohort are enrolled in one term."""

    term_id: uuid.UUID
    academic_year: str
    semester: str
    enrolled: int | None = Field(description="Null when the cohort is suppressed.")


class RetentionReportRead(_CamelModel):
    """Retention of an entry-year cohort (AC-RPT-002.3)."""

    entry_year: int
    cohort_size: int | None
    suppressed: bool
    terms: list[RetentionTermRow]
    shifted: int | None
    dropped: int | None
    graduated: int | None


Money = Field(pattern=r"^-?\d+\.\d{2}$", examples=["3450.00"])


class _FinanceModel(BaseModel):
    """Serialised in camelCase; amounts are decimal strings with two places."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class CollectionFigures(_FinanceModel):
    """Collection totals of a program, or of the whole term (AC-RPT-003.1)."""

    assessed: str = Money
    fhe_covered: str = Money
    collected: str = Money
    outstanding: str = Money
    collection_rate: str | None = Field(
        description=(
            "Collected as a percent of what students owe (assessed minus FHE "
            "covered), two decimals; null when nothing is owed."
        ),
        examples=["64.49"],
    )


class CollectionProgramRow(CollectionFigures):
    """One program's collection totals. No student identity."""

    program_id: uuid.UUID
    program_code: str
    program_name: str


class CollectionsReportRead(_FinanceModel):
    """Collections for one term, by program (AC-RPT-003.1). Totals only."""

    term_id: uuid.UUID
    academic_year: str
    semester: str
    programs: list[CollectionProgramRow]
    overall: CollectionFigures


class RevenueRow(_FinanceModel):
    """Collected amount for one term, program, and fee type (AC-RPT-003.2)."""

    term_id: uuid.UUID
    academic_year: str
    semester: str
    program_id: uuid.UUID
    program_code: str
    program_name: str
    fee_type: str = Field(
        description="TUITION, REGISTRATION, LAB, MISC, LATE_PENALTY, or OTHER."
    )
    collected: str = Money


class RevenueReportRead(_FinanceModel):
    """Collected amounts per term, program, and fee type over a term range."""

    from_term_id: uuid.UUID
    to_term_id: uuid.UUID
    fee_types: list[str]
    rows: list[RevenueRow]
    collected: str = Money
