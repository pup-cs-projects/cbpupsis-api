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
