"""Collection and revenue reports for Finance (US-RPT-003).

Totals only, never a student's name or number (AC-RPT-003.5). Amounts are
decimal strings with two places. Exports render the same report object, so a
file always holds exactly the numbers on screen (AC-RPT-003.3).
"""

from __future__ import annotations

import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academics import client as academics_client
from cbpupsis_shared.domains.billing import client as billing_client
from cbpupsis_shared.domains.curriculum import client as curriculum_client
from cbpupsis_shared.domains.reports.constants import VALID_EXPORT_FORMATS
from cbpupsis_shared.domains.reports.exceptions import (
    InvalidInputError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.reports.exports import render_table_csv, render_table_pdf
from cbpupsis_shared.domains.reports.schemas import (
    CollectionFigures,
    CollectionProgramRow,
    CollectionsReportRead,
    RevenueReportRead,
    RevenueRow,
)

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
#: Fee types every revenue row group lists; the rest appear only when non-zero.
MAIN_FEE_TYPES = ("TUITION", "REGISTRATION", "LAB", "MISC")
#: Record ids the CSV carries for joining; the printed PDF leaves them out.
_ID_COLUMNS = frozenset({"programId", "termId"})


def _money(value: Decimal) -> str:
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")


def _parse_uuid(value: str | uuid.UUID | None, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if value is None or not str(value).strip():
        raise InvalidInputError(f"{name} is required")
    try:
        return uuid.UUID(str(value).strip())
    except ValueError:
        raise InvalidInputError(f"Invalid {name}: {value}") from None


def _export_format(value: str | None) -> str:
    fmt = (value or "csv").strip().lower()
    if fmt not in VALID_EXPORT_FORMATS:
        raise InvalidInputError(f"Unknown export format: {value}")
    return fmt


async def _term_or_404(db: AsyncSession, term_id: uuid.UUID):
    term = await academics_client.get_term_by_id(db, term_id)
    if term is None:
        raise ResourceNotFoundError(f"Unknown termId: {term_id}")
    return term


def _figures(
    assessed: Decimal, covered: Decimal, collected: Decimal, outstanding: Decimal
) -> dict[str, object]:
    owed = assessed - covered
    rate = _money(collected * 100 / owed) if owed > 0 else None
    return {
        "assessed": _money(assessed),
        "fhe_covered": _money(covered),
        "collected": _money(collected),
        "outstanding": _money(outstanding),
        "collection_rate": rate,
    }


# --------------------------------------------------------------------------- #
# Collections (AC-RPT-003.1)                                                  #
# --------------------------------------------------------------------------- #


async def collections_report(
    db: AsyncSession, *, term_id: str | uuid.UUID | None
) -> CollectionsReportRead:
    """Assessed, FHE covered, collected, outstanding, and rate per program."""
    term_uuid = _parse_uuid(term_id, "termId")
    term = await _term_or_404(db, term_uuid)
    totals = await billing_client.term_program_collections(db, [term_uuid])
    programs = await curriculum_client.programs_by_ids(
        db, {t.program_id for t in totals}
    )
    rows = []
    for total in totals:
        program = programs.get(total.program_id)
        rows.append(
            CollectionProgramRow(
                program_id=total.program_id,
                program_code=program.code if program else "UNKNOWN",
                program_name=program.name if program else "Unknown program",
                **_figures(
                    total.assessed,
                    total.fhe_covered,
                    total.collected,
                    total.outstanding,
                ),
            )
        )
    rows.sort(key=lambda r: (r.program_code, str(r.program_id)))
    overall = CollectionFigures(
        **_figures(
            sum((t.assessed for t in totals), ZERO),
            sum((t.fhe_covered for t in totals), ZERO),
            sum((t.collected for t in totals), ZERO),
            sum((t.outstanding for t in totals), ZERO),
        )
    )
    return CollectionsReportRead(
        term_id=term.id,
        academic_year=term.academic_year,
        semester=term.semester,
        programs=rows,
        overall=overall,
    )


def _collections_table(
    report: CollectionsReportRead,
) -> tuple[list[str], list[list[object]]]:
    headers = [
        "programId",
        "programCode",
        "programName",
        "assessed",
        "fheCovered",
        "collected",
        "outstanding",
        "collectionRate",
    ]

    def figures(row: CollectionFigures) -> list[object]:
        return [
            row.assessed,
            row.fhe_covered,
            row.collected,
            row.outstanding,
            row.collection_rate,
        ]

    rows: list[list[object]] = [
        [r.program_id, r.program_code, r.program_name, *figures(r)]
        for r in report.programs
    ]
    rows.append(["", "TOTAL", "All programs", *figures(report.overall)])
    return headers, rows


# --------------------------------------------------------------------------- #
# Revenue (AC-RPT-003.2)                                                      #
# --------------------------------------------------------------------------- #


async def revenue_report(
    db: AsyncSession,
    *,
    from_term_id: str | uuid.UUID | None,
    to_term_id: str | uuid.UUID | None,
) -> RevenueReportRead:
    """Collected amounts per term, program, and fee type over a term range."""
    from_uuid = _parse_uuid(from_term_id, "fromTermId")
    to_uuid = _parse_uuid(to_term_id, "toTermId")
    first = await _term_or_404(db, from_uuid)
    last = await _term_or_404(db, to_uuid)
    if first.start_date is None or last.start_date is None:
        raise InvalidInputError("The term range needs terms with start dates")
    if first.start_date > last.start_date:
        raise InvalidInputError("fromTermId must not start after toTermId")

    terms = sorted(
        (
            t
            for t in await academics_client.list_all_terms(db)
            if t.start_date is not None
            and first.start_date <= t.start_date <= last.start_date
        ),
        key=lambda t: (t.start_date, t.academic_year, t.semester),
    )
    order = {t.id: index for index, t in enumerate(terms)}
    totals = await billing_client.term_program_collections(db, list(order))
    programs = await curriculum_client.programs_by_ids(
        db, {t.program_id for t in totals}
    )
    by_id = {t.id: t for t in terms}

    rows: list[RevenueRow] = []
    for total in totals:
        term = by_id[total.term_id]
        program = programs.get(total.program_id)
        for fee_type in billing_client.REPORT_FEE_TYPES:
            amount = total.by_fee.get(fee_type, ZERO)
            if fee_type not in MAIN_FEE_TYPES and amount == 0:
                continue
            rows.append(
                RevenueRow(
                    term_id=term.id,
                    academic_year=term.academic_year,
                    semester=term.semester,
                    program_id=total.program_id,
                    program_code=program.code if program else "UNKNOWN",
                    program_name=program.name if program else "Unknown program",
                    fee_type=fee_type,
                    collected=_money(amount),
                )
            )
    fee_rank = {f: i for i, f in enumerate(billing_client.REPORT_FEE_TYPES)}
    rows.sort(key=lambda r: (order[r.term_id], r.program_code, fee_rank[r.fee_type]))
    return RevenueReportRead(
        from_term_id=from_uuid,
        to_term_id=to_uuid,
        fee_types=list(billing_client.REPORT_FEE_TYPES),
        rows=rows,
        collected=_money(sum((t.collected for t in totals), ZERO)),
    )


def _revenue_table(
    report: RevenueReportRead,
) -> tuple[list[str], list[list[object]]]:
    headers = [
        "termId",
        "term",
        "programId",
        "programCode",
        "programName",
        "feeType",
        "collected",
    ]
    rows: list[list[object]] = [
        [
            r.term_id,
            f"{r.academic_year} {r.semester}",
            r.program_id,
            r.program_code,
            r.program_name,
            r.fee_type,
            r.collected,
        ]
        for r in report.rows
    ]
    rows.append(["", "", "", "TOTAL", "All programs", "ALL", report.collected])
    return headers, rows


# --------------------------------------------------------------------------- #
# Exports (AC-RPT-003.3)                                                      #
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


async def export_collections_report(
    db: AsyncSession, *, term_id: str | uuid.UUID | None, export_format: str | None
) -> tuple[bytes, str, str]:
    """The collections report as CSV or PDF, holding the same amounts."""
    fmt = _export_format(export_format)
    report = await collections_report(db, term_id=term_id)
    return _render(
        fmt,
        "collections-report",
        "Collections Report (PHP)",
        [f"Academic Term: {report.academic_year} {report.semester}"],
        _collections_table(report),
    )


async def export_revenue_report(
    db: AsyncSession,
    *,
    from_term_id: str | uuid.UUID | None,
    to_term_id: str | uuid.UUID | None,
    export_format: str | None,
) -> tuple[bytes, str, str]:
    """The revenue report as CSV or PDF, holding the same amounts."""
    fmt = _export_format(export_format)
    report = await revenue_report(db, from_term_id=from_term_id, to_term_id=to_term_id)
    first = await _term_or_404(db, report.from_term_id)
    last = await _term_or_404(db, report.to_term_id)
    return _render(
        fmt,
        "revenue-report",
        "Revenue Report (PHP)",
        [
            f"From: {first.academic_year} {first.semester}",
            f"To: {last.academic_year} {last.semester}",
        ],
        _revenue_table(report),
    )
