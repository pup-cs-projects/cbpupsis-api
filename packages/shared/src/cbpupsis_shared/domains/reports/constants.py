"""Constants for the reports domain."""

from __future__ import annotations

READ_ENROLLMENT_REPORT = "ReadEnrollmentReport"

VALID_GROUP_BY: frozenset[str] = frozenset(
    {"program", "status", "yearLevel", "year_level", "sex", "section"}
)

VALID_EXPORT_FORMATS: frozenset[str] = frozenset({"csv", "pdf"})

READ_ACADEMIC_REPORT = "ReadAcademicReport"
READ_FINANCIAL_REPORT = "ReadFinancialReport"

#: Groups smaller than this show no counts (AC-RPT-002.6), so no one student can
#: be singled out from an aggregate.
MIN_GROUP_SIZE = 5

#: The marks the grade distribution counts, in display order (AC-RPT-002.1).
#: PASS and FAIL are the marks of Pass/Fail courses.
REPORT_MARKS: tuple[str, ...] = (
    "1.00",
    "1.25",
    "1.50",
    "1.75",
    "2.00",
    "2.25",
    "2.50",
    "2.75",
    "3.00",
    "5.00",
    "INC",
    "W",
    "PASS",
    "FAIL",
)
NUMERIC_REPORT_MARKS: frozenset[str] = frozenset(REPORT_MARKS[:10])
PASSING_REPORT_MARKS: frozenset[str] = frozenset(REPORT_MARKS[:9]) | {"PASS"}

#: Report keys of the stored standing tiers (docs/BUSINESS-RP.md section 6).
STANDING_TIER_KEYS: dict[str, str] = {
    "good standing": "GOOD_STANDING",
    "warning level 1": "WARNING_L1",
    "warning level 2": "WARNING_L2",
    "probation": "PROBATION",
    "college dropping": "COLLEGE_DROPPING",
    "university dismissal": "UNIVERSITY_DISMISSAL",
}
REPORT_STANDING_TIERS: tuple[str, ...] = tuple(STANDING_TIER_KEYS.values())

#: Text shown in exports in place of a suppressed count.
SUPPRESSED_LABEL = "fewer than 5"
