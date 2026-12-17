"""In-memory export renderers for the reports domain (CSV and PDF)."""

from __future__ import annotations

import csv
import html
import io
from collections.abc import Sequence
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from cbpupsis_shared.domains.reports.schemas import EnrollmentReportRead


def render_csv(report: EnrollmentReportRead) -> bytes:
    """Render enrollment report numbers to CSV format."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["group", "count"])
    for row in report.rows:
        writer.writerow([row.group, row.count])
    writer.writerow(["Total", report.total])
    return output.getvalue().encode("utf-8")


def render_pdf(report: EnrollmentReportRead, term_label: str = "") -> bytes:
    """Render enrollment report numbers to a clean, printable PDF table."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#4A5568"),
    )
    cell_style = ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
    )
    cell_bold = ParagraphStyle(
        "TableCellBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
    )

    elements = [
        Paragraph("Polytechnic University of the Philippines", title_style),
        Spacer(1, 4),
        Paragraph("Enrollment Statistics Analysis Report", subtitle_style),
    ]

    if term_label:
        elements.append(
            Paragraph(f"Academic Term: {html.escape(str(term_label))}", subtitle_style)
        )

    elements.append(Spacer(1, 14))

    table_data = [[Paragraph("Group", cell_bold), Paragraph("Count", cell_bold)]]
    for row in report.rows:
        escaped_group = html.escape(str(row.group))
        table_data.append(
            [
                Paragraph(escaped_group, cell_style),
                Paragraph(str(row.count), cell_style),
            ]
        )

    table_data.append(
        [
            Paragraph("Total", cell_bold),
            Paragraph(str(report.total), cell_bold),
        ]
    )

    table = Table(table_data, colWidths=[350, 150])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EDF2F7")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1A202C")),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#CBD5E0")),
                ("LINEBELOW", (0, -1), (-1, -1), 1, colors.HexColor("#CBD5E0")),
                ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#CBD5E0")),
            ]
        )
    )
    elements.append(table)
    doc.build(elements)
    return buffer.getvalue()


def render_table_csv(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> bytes:
    """Render a report table to CSV, one line per row, values as shown on screen."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if value is None else value for value in row])
    return output.getvalue().encode("utf-8")


def render_table_pdf(
    title: str,
    subtitle_lines: Sequence[str],
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    hidden: frozenset[str] = frozenset(),
) -> bytes:
    """Render a report table to a landscape PDF holding the same values as the CSV.

    Columns named in ``hidden`` (record ids a reader cannot use) are left out.
    """
    keep = [i for i, h in enumerate(headers) if h not in hidden]
    headers = [headers[i] for i in keep]
    rows = [[row[i] for i in keep] for row in rows]
    buffer = BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page,
        leftMargin=24,
        rightMargin=24,
        topMargin=24,
        bottomMargin=24,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#4A5568"),
    )
    cell_style = ParagraphStyle(
        "TableCell", parent=styles["Normal"], fontName="Helvetica", fontSize=7
    )
    head_style = ParagraphStyle(
        "TableHead", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7
    )

    elements: list = [
        Paragraph("Polytechnic University of the Philippines", title_style),
        Paragraph(html.escape(title), subtitle_style),
    ]
    elements.extend(
        Paragraph(html.escape(line), subtitle_style) for line in subtitle_lines
    )
    elements.append(Spacer(1, 10))

    table_data = [[Paragraph(html.escape(str(h)), head_style) for h in headers]]
    table_data.extend(
        [
            Paragraph(html.escape("" if value is None else str(value)), cell_style)
            for value in row
        ]
        for row in rows
    )
    width = (page[0] - 48) / max(len(headers), 1)
    table = Table(table_data, colWidths=[width] * len(headers), repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EDF2F7")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E0")),
            ]
        )
    )
    elements.append(table)
    doc.build(elements)
    return buffer.getvalue()
