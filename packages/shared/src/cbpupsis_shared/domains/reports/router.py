"""HTTP routes for the admin reports and their CSV and PDF exports."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.reports import academic, financial, service
from cbpupsis_shared.domains.reports.dependencies import (
    ReportScope,
    require_academic_report_scope,
    require_financial_report_access,
    require_report_scope,
)
from cbpupsis_shared.domains.reports.schemas import (
    CollectionsReportRead,
    EnrollmentReportRead,
    GradeDistributionReportRead,
    RetentionReportRead,
    RevenueReportRead,
    StandingReportRead,
)

router = APIRouter()


@router.get(
    "/enrollment",
    response_model=EnrollmentReportRead,
    operation_id="get_admin_enrollment_report",
)
async def get_enrollment_report(
    term_id: str | None = Query(default=None, alias="termId"),
    program_code: str | None = Query(default=None, alias="programCode"),
    status: str | None = Query(default=None),
    group_by: str = Query(default="program", alias="groupBy"),
    scope: ReportScope = Depends(require_report_scope),
    db: AsyncSession = Depends(get_db),
) -> EnrollmentReportRead:
    """Return enrollment counts grouped by field, filtered to caller's role scope."""
    return await service.generate_enrollment_report(
        db,
        term_id=term_id,
        group_by=group_by,
        program_code=program_code,
        status=status,
        scope=scope,
    )


@router.get(
    "/enrollment/export",
    operation_id="export_admin_enrollment_report",
)
async def export_enrollment_report(
    term_id: str | None = Query(default=None, alias="termId"),
    program_code: str | None = Query(default=None, alias="programCode"),
    status: str | None = Query(default=None),
    group_by: str = Query(default="program", alias="groupBy"),
    export_format: str = Query(default="csv", alias="format"),
    scope: ReportScope = Depends(require_report_scope),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export enrollment report numbers as a downloadable CSV or PDF file."""
    content, media_type, filename = await service.export_enrollment_report(
        db,
        term_id=term_id,
        group_by=group_by,
        program_code=program_code,
        status=status,
        export_format=export_format,
        scope=scope,
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


_ACADEMIC_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "INVALID_INPUT: a missing or malformed query value."},
    403: {"description": "AUTH_INSUFFICIENT_ROLE: Finance and other roles."},
    404: {"description": "RESOURCE_NOT_FOUND: unknown term, course, or program."},
}


def _file(content: bytes, media_type: str, filename: str) -> Response:
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/grade-distribution",
    response_model=GradeDistributionReportRead,
    operation_id="get_admin_grade_distribution_report",
    responses=_ACADEMIC_ERRORS,
)
async def get_grade_distribution_report(
    term_id: str | None = Query(default=None, alias="termId"),
    course_id: str | None = Query(default=None, alias="courseId"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> GradeDistributionReportRead:
    """Mark counts, mean, and pass rate per section of a course (AC-RPT-002.1)."""
    return await academic.grade_distribution_report(
        db, term_id=term_id, course_id=course_id, scope=scope
    )


@router.get(
    "/grade-distribution/export",
    operation_id="export_admin_grade_distribution_report",
    responses=_ACADEMIC_ERRORS,
)
async def export_grade_distribution_report(
    term_id: str | None = Query(default=None, alias="termId"),
    course_id: str | None = Query(default=None, alias="courseId"),
    export_format: str = Query(default="csv", alias="format"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The grade distribution as a CSV or PDF file (AC-RPT-002.4)."""
    return _file(
        *await academic.export_grade_distribution_report(
            db,
            term_id=term_id,
            course_id=course_id,
            export_format=export_format,
            scope=scope,
        )
    )


@router.get(
    "/standing",
    response_model=StandingReportRead,
    operation_id="get_admin_standing_report",
    responses=_ACADEMIC_ERRORS,
)
async def get_standing_report(
    term_id: str | None = Query(default=None, alias="termId"),
    program_code: str | None = Query(default=None, alias="programCode"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> StandingReportRead:
    """Counts per standing tier by program and year level (AC-RPT-002.2)."""
    return await academic.standing_report(
        db, term_id=term_id, program_code=program_code, scope=scope
    )


@router.get(
    "/standing/export",
    operation_id="export_admin_standing_report",
    responses=_ACADEMIC_ERRORS,
)
async def export_standing_report(
    term_id: str | None = Query(default=None, alias="termId"),
    program_code: str | None = Query(default=None, alias="programCode"),
    export_format: str = Query(default="csv", alias="format"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The academic standing report as a CSV or PDF file (AC-RPT-002.4)."""
    return _file(
        *await academic.export_standing_report(
            db,
            term_id=term_id,
            program_code=program_code,
            export_format=export_format,
            scope=scope,
        )
    )


@router.get(
    "/retention",
    response_model=RetentionReportRead,
    operation_id="get_admin_retention_report",
    responses=_ACADEMIC_ERRORS,
)
async def get_retention_report(
    entry_year: str | None = Query(default=None, alias="entryYear"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> RetentionReportRead:
    """An entry-year cohort's enrollment per later term (AC-RPT-002.3)."""
    return await academic.retention_report(db, entry_year=entry_year, scope=scope)


@router.get(
    "/retention/export",
    operation_id="export_admin_retention_report",
    responses=_ACADEMIC_ERRORS,
)
async def export_retention_report(
    entry_year: str | None = Query(default=None, alias="entryYear"),
    export_format: str = Query(default="csv", alias="format"),
    scope: ReportScope = Depends(require_academic_report_scope),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The retention report as a CSV or PDF file (AC-RPT-002.4)."""
    return _file(
        *await academic.export_retention_report(
            db, entry_year=entry_year, export_format=export_format, scope=scope
        )
    )


_FINANCIAL_ERRORS: dict[int | str, dict[str, str]] = {
    400: {
        "description": "INVALID_INPUT: a malformed id, or fromTermId after toTermId."
    },
    403: {"description": "AUTH_INSUFFICIENT_ROLE: every role but Finance."},
    404: {"description": "RESOURCE_NOT_FOUND: unknown term."},
}


@router.get(
    "/collections",
    response_model=CollectionsReportRead,
    operation_id="get_admin_collections_report",
    responses=_FINANCIAL_ERRORS,
)
async def get_collections_report(
    term_id: str | None = Query(default=None, alias="termId"),
    _finance: uuid.UUID = Depends(require_financial_report_access),
    db: AsyncSession = Depends(get_db),
) -> CollectionsReportRead:
    """Collections for a term by program, totals only (AC-RPT-003.1)."""
    return await financial.collections_report(db, term_id=term_id)


@router.get(
    "/collections/export",
    operation_id="export_admin_collections_report",
    responses=_FINANCIAL_ERRORS,
)
async def export_collections_report(
    term_id: str | None = Query(default=None, alias="termId"),
    export_format: str = Query(default="csv", alias="format"),
    _finance: uuid.UUID = Depends(require_financial_report_access),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The collections report as a CSV or PDF file (AC-RPT-003.3)."""
    return _file(
        *await financial.export_collections_report(
            db, term_id=term_id, export_format=export_format
        )
    )


@router.get(
    "/revenue",
    response_model=RevenueReportRead,
    operation_id="get_admin_revenue_report",
    responses=_FINANCIAL_ERRORS,
)
async def get_revenue_report(
    from_term_id: str | None = Query(default=None, alias="fromTermId"),
    to_term_id: str | None = Query(default=None, alias="toTermId"),
    _finance: uuid.UUID = Depends(require_financial_report_access),
    db: AsyncSession = Depends(get_db),
) -> RevenueReportRead:
    """Collected amounts per term, program, and fee type (AC-RPT-003.2)."""
    return await financial.revenue_report(
        db, from_term_id=from_term_id, to_term_id=to_term_id
    )


@router.get(
    "/revenue/export",
    operation_id="export_admin_revenue_report",
    responses=_FINANCIAL_ERRORS,
)
async def export_revenue_report(
    from_term_id: str | None = Query(default=None, alias="fromTermId"),
    to_term_id: str | None = Query(default=None, alias="toTermId"),
    export_format: str = Query(default="csv", alias="format"),
    _finance: uuid.UUID = Depends(require_financial_report_access),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The revenue report as a CSV or PDF file (AC-RPT-003.3)."""
    return _file(
        *await financial.export_revenue_report(
            db,
            from_term_id=from_term_id,
            to_term_id=to_term_id,
            export_format=export_format,
        )
    )
