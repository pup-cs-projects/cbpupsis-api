"""Academic performance reports: grade distribution, standing, retention (US-RPT-002).

Every report returns counts only, filtered to the caller's scope (Chair: own
department, Dean: own college, Registrar: all), and shows no numbers for a group
of 1 to 4 students (AC-RPT-002.6). Exports render the same report object, so a
file always holds exactly the numbers on screen (AC-RPT-002.4).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academic_standing import client as standing_client
from cbpupsis_shared.domains.academics import client as academics_client
from cbpupsis_shared.domains.curriculum import client as curriculum_client
from cbpupsis_shared.domains.enrollment import client as enrollment_client
from cbpupsis_shared.domains.grading import client as grading_client
from cbpupsis_shared.domains.reports.constants import (
    MIN_GROUP_SIZE,
    NUMERIC_REPORT_MARKS,
    PASSING_REPORT_MARKS,
    REPORT_MARKS,
    REPORT_STANDING_TIERS,
    STANDING_TIER_KEYS,
    SUPPRESSED_LABEL,
    VALID_EXPORT_FORMATS,
)
from cbpupsis_shared.domains.reports.dependencies import ReportScope
from cbpupsis_shared.domains.reports.exceptions import (
    InvalidInputError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.reports.exports import render_table_csv, render_table_pdf
from cbpupsis_shared.domains.reports.schemas import (
    GradeDistributionReportRead,
    GradeDistributionSection,
    RetentionReportRead,
    RetentionTermRow,
    StandingReportRead,
    StandingReportRow,
)

_CENT = Decimal("0.01")
MIN_ENTRY_YEAR = 1900
MAX_ENTRY_YEAR = 2999
#: Record ids the CSV carries for joining; the printed PDF leaves them out.
_ID_COLUMNS = frozenset({"sectionId", "termId"})


def _two_places(value: Decimal) -> str:
    return format(value.quantize(_CENT, rounding=ROUND_HALF_UP), ".2f")


def _parse_uuid(value: str | uuid.UUID | None, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if value is None or not str(value).strip():
        raise InvalidInputError(f"{name} is required")
    try:
        return uuid.UUID(str(value).strip())
    except ValueError:
        raise InvalidInputError(f"Invalid {name}: {value}") from None


def _parse_entry_year(value: str | int | None) -> int:
    if value is None or not str(value).strip():
        raise InvalidInputError("entryYear is required")
    text = str(value).strip()
    if not text.isdigit() or len(text) != 4:
        raise InvalidInputError(f"Invalid entryYear: {value}")
    year = int(text)
    if not MIN_ENTRY_YEAR <= year <= MAX_ENTRY_YEAR:
        raise InvalidInputError(f"Invalid entryYear: {value}")
    return year


def _export_format(value: str | None) -> str:
    fmt = (value or "csv").strip().lower()
    if fmt not in VALID_EXPORT_FORMATS:
        raise InvalidInputError(f"Unknown export format: {value}")
    return fmt


def _scope_filter(scope: ReportScope) -> tuple[str | None, str | None]:
    if scope.is_all:
        return None, None
    return scope.department_id, scope.college_id


def _suppress(size: int) -> bool:
    """A group of 1 to 4 students shows no numbers (AC-RPT-002.6)."""
    return 0 < size < MIN_GROUP_SIZE


async def _term_or_404(db: AsyncSession, term_id: uuid.UUID):
    term = await academics_client.get_term_by_id(db, term_id)
    if term is None:
        raise ResourceNotFoundError(f"Unknown termId: {term_id}")
    return term


# --------------------------------------------------------------------------- #
# Grade distribution (AC-RPT-002.1)                                           #
# --------------------------------------------------------------------------- #


def _section_row(
    section_id: uuid.UUID, name: str, marks: dict[str, int]
) -> GradeDistributionSection:
    total = sum(marks.values())
    if _suppress(total):
        return GradeDistributionSection(
            section_id=section_id,
            section_name=name,
            count=None,
            suppressed=True,
            counts=None,
            mean=None,
            pass_rate=None,
        )
    counts = {mark: marks.get(mark, 0) for mark in REPORT_MARKS}
    numeric = [(Decimal(m), n) for m, n in marks.items() if m in NUMERIC_REPORT_MARKS]
    numeric_count = sum(n for _, n in numeric)
    mean = (
        _two_places(sum((m * n for m, n in numeric), Decimal(0)) / numeric_count)
        if numeric_count
        else None
    )
    passed = sum(n for m, n in marks.items() if m in PASSING_REPORT_MARKS)
    pass_rate = _two_places(Decimal(passed) * 100 / Decimal(total)) if total else None
    return GradeDistributionSection(
        section_id=section_id,
        section_name=name,
        count=total,
        suppressed=False,
        counts=counts,
        mean=mean,
        pass_rate=pass_rate,
    )


async def grade_distribution_report(
    db: AsyncSession,
    *,
    term_id: str | uuid.UUID | None,
    course_id: str | uuid.UUID | None,
    scope: ReportScope,
) -> GradeDistributionReportRead:
    """Mark counts, mean, and pass rate for each section of a course in a term."""
    term_uuid = _parse_uuid(term_id, "termId")
    course_uuid = _parse_uuid(course_id, "courseId")
    await _term_or_404(db, term_uuid)
    courses = await curriculum_client.schedule_courses(db, [course_uuid])
    if not courses:
        raise ResourceNotFoundError(f"Unknown courseId: {course_uuid}")
    course = courses[0]

    department, college = _scope_filter(scope)
    rows = await grading_client.grade_distribution_counts(
        db,
        term_id=term_uuid,
        course_id=course_uuid,
        department=department,
        college=college,
    )
    names: dict[uuid.UUID, str] = {}
    marks: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
    for section_id, section_name, mark, count in rows:
        names[section_id] = section_name
        key = mark.strip().upper()
        marks[section_id][key] = marks[section_id].get(key, 0) + count

    sections = [
        _section_row(section_id, names[section_id], marks[section_id])
        for section_id in sorted(names, key=lambda sid: (names[sid], str(sid)))
    ]
    return GradeDistributionReportRead(
        term_id=term_uuid,
        course_id=course_uuid,
        course_code=course.course_code,
        course_title=course.title,
        marks=list(REPORT_MARKS),
        sections=sections,
    )


def _grade_distribution_table(
    report: GradeDistributionReportRead,
) -> tuple[list[str], list[list[object]]]:
    headers = [
        "sectionId",
        "sectionName",
        "count",
        *report.marks,
        "mean",
        "passRate",
    ]
    rows: list[list[object]] = []
    for section in report.sections:
        if section.suppressed:
            blanks = [""] * (len(report.marks) + 2)
            rows.append(
                [section.section_id, section.section_name, SUPPRESSED_LABEL, *blanks]
            )
            continue
        counts = section.counts or {}
        rows.append(
            [
                section.section_id,
                section.section_name,
                section.count,
                *(counts.get(mark, 0) for mark in report.marks),
                section.mean,
                section.pass_rate,
            ]
        )
    return headers, rows


# --------------------------------------------------------------------------- #
# Academic standing (AC-RPT-002.2)                                            #
# --------------------------------------------------------------------------- #


def _tier_key(standing: str) -> str | None:
    normal = standing.strip().lower().replace("_", " ")
    if normal in STANDING_TIER_KEYS:
        return STANDING_TIER_KEYS[normal]
    upper = standing.strip().upper()
    return upper if upper in REPORT_STANDING_TIERS else None


async def standing_report(
    db: AsyncSession,
    *,
    term_id: str | uuid.UUID | None,
    program_code: str | None,
    scope: ReportScope,
) -> StandingReportRead:
    """Counts per standing tier by program and year level for one term."""
    term_uuid = _parse_uuid(term_id, "termId")
    await _term_or_404(db, term_uuid)
    code = program_code.strip() if program_code and program_code.strip() else None
    if code is not None:
        known = await curriculum_client.active_programs_by_code(db, [code])
        if code.upper() not in known:
            raise ResourceNotFoundError(f"Unknown programCode: {code}")

    department, college = _scope_filter(scope)
    rows = await standing_client.standing_report_counts(
        db,
        term_id=term_uuid,
        program_code=code,
        department=department,
        college=college,
    )
    groups: dict[tuple[str, int], dict[str, int]] = defaultdict(dict)
    sizes: dict[tuple[str, int], int] = defaultdict(int)
    program_names: dict[str, str] = {}
    for prog_code, prog_name, year_level, standing, count in rows:
        key = (prog_code, year_level)
        program_names[prog_code] = prog_name
        sizes[key] += count
        tier = _tier_key(standing)
        if tier is not None:
            groups[key][tier] = groups[key].get(tier, 0) + count

    report_rows = []
    for key in sorted(sizes):
        prog_code, year_level = key
        size = sizes[key]
        suppressed = _suppress(size)
        report_rows.append(
            StandingReportRow(
                program_code=prog_code,
                program_name=program_names[prog_code],
                year_level=year_level,
                count=None if suppressed else size,
                suppressed=suppressed,
                tiers=None
                if suppressed
                else {t: groups[key].get(t, 0) for t in REPORT_STANDING_TIERS},
            )
        )
    return StandingReportRead(
        term_id=term_uuid,
        program_code=code,
        tiers=list(REPORT_STANDING_TIERS),
        rows=report_rows,
    )


def _standing_table(
    report: StandingReportRead,
) -> tuple[list[str], list[list[object]]]:
    headers = ["programCode", "programName", "yearLevel", "count", *report.tiers]
    rows: list[list[object]] = []
    for row in report.rows:
        if row.suppressed:
            rows.append(
                [
                    row.program_code,
                    row.program_name,
                    row.year_level,
                    SUPPRESSED_LABEL,
                    *([""] * len(report.tiers)),
                ]
            )
            continue
        tiers = row.tiers or {}
        rows.append(
            [
                row.program_code,
                row.program_name,
                row.year_level,
                row.count,
                *(tiers.get(t, 0) for t in report.tiers),
            ]
        )
    return headers, rows


# --------------------------------------------------------------------------- #
# Retention (AC-RPT-002.3)                                                    #
# --------------------------------------------------------------------------- #


def _start_year(academic_year: str) -> int | None:
    head = academic_year.strip()[:4]
    return int(head) if head.isdigit() else None


async def retention_report(
    db: AsyncSession,
    *,
    entry_year: str | int | None,
    scope: ReportScope,
) -> RetentionReportRead:
    """How many of an entry-year cohort are enrolled in each later term.

    The cohort is every in-scope student whose student number starts with the
    entry year. Terms listed are those whose academic year starts in or after it.
    """
    year = _parse_entry_year(entry_year)
    department, college = _scope_filter(scope)
    (
        (cohort, shifted, dropped, graduated),
        by_term,
    ) = await enrollment_client.retention_report_counts(
        db, entry_year=year, department=department, college=college
    )
    suppressed = _suppress(cohort)
    terms = [
        term
        for term in await academics_client.list_all_terms(db)
        if (_start_year(term.academic_year) or 0) >= year
    ]
    terms.sort(key=lambda t: (t.start_date is None, t.start_date, t.academic_year))
    return RetentionReportRead(
        entry_year=year,
        cohort_size=None if suppressed else cohort,
        suppressed=suppressed,
        terms=[
            RetentionTermRow(
                term_id=term.id,
                academic_year=term.academic_year,
                semester=term.semester,
                enrolled=None if suppressed else by_term.get(term.id, 0),
            )
            for term in terms
        ],
        shifted=None if suppressed else shifted,
        dropped=None if suppressed else dropped,
        graduated=None if suppressed else graduated,
    )


def _retention_table(
    report: RetentionReportRead,
) -> tuple[list[str], list[list[object]]]:
    def shown(value: int | None) -> object:
        return SUPPRESSED_LABEL if report.suppressed else value

    headers = ["termId", "term", "enrolled"]
    rows: list[list[object]] = [
        [t.term_id, f"{t.academic_year} {t.semester}", shown(t.enrolled)]
        for t in report.terms
    ]
    rows.append(["", "cohortSize", shown(report.cohort_size)])
    rows.append(["", "shifted", shown(report.shifted)])
    rows.append(["", "dropped", shown(report.dropped)])
    rows.append(["", "graduated", shown(report.graduated)])
    return headers, rows


# --------------------------------------------------------------------------- #
# Exports (AC-RPT-002.4)                                                      #
# --------------------------------------------------------------------------- #


def _render(
    fmt: str,
    slug: str,
    title: str,
    subtitle: list[str],
    table: tuple[list[str], list[list[object]]],
) -> tuple[bytes, str, str]:
    headers, rows = table
    if fmt == "csv":
        return (
            render_table_csv(headers, rows),
            "text/csv; charset=utf-8",
            f"{slug}.csv",
        )
    return (
        render_table_pdf(title, subtitle, headers, rows, hidden=_ID_COLUMNS),
        "application/pdf",
        f"{slug}.pdf",
    )


async def export_grade_distribution_report(
    db: AsyncSession,
    *,
    term_id: str | uuid.UUID | None,
    course_id: str | uuid.UUID | None,
    export_format: str | None,
    scope: ReportScope,
) -> tuple[bytes, str, str]:
    """The grade distribution as CSV or PDF, holding the same numbers."""
    fmt = _export_format(export_format)
    report = await grade_distribution_report(
        db, term_id=term_id, course_id=course_id, scope=scope
    )
    term = await _term_or_404(db, report.term_id)
    return _render(
        fmt,
        "grade-distribution-report",
        "Grade Distribution Report",
        [
            f"Academic Term: {term.academic_year} {term.semester}",
            f"Course: {report.course_code} {report.course_title}",
        ],
        _grade_distribution_table(report),
    )


async def export_standing_report(
    db: AsyncSession,
    *,
    term_id: str | uuid.UUID | None,
    program_code: str | None,
    export_format: str | None,
    scope: ReportScope,
) -> tuple[bytes, str, str]:
    """The academic standing report as CSV or PDF, holding the same numbers."""
    fmt = _export_format(export_format)
    report = await standing_report(
        db, term_id=term_id, program_code=program_code, scope=scope
    )
    term = await _term_or_404(db, report.term_id)
    return _render(
        fmt,
        "academic-standing-report",
        "Academic Standing Report",
        [f"Academic Term: {term.academic_year} {term.semester}"],
        _standing_table(report),
    )


async def export_retention_report(
    db: AsyncSession,
    *,
    entry_year: str | int | None,
    export_format: str | None,
    scope: ReportScope,
) -> tuple[bytes, str, str]:
    """The retention report as CSV or PDF, holding the same numbers."""
    fmt = _export_format(export_format)
    report = await retention_report(db, entry_year=entry_year, scope=scope)
    return _render(
        fmt,
        "retention-report",
        "Retention Report",
        [f"Entry Year: {report.entry_year}"],
        _retention_table(report),
    )
