"""Official transcript and honorable dismissal PDF renderers (US-FORM-005)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path

import reportlab
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from cbpupsis_shared.domains.grading.schemas import TranscriptRead

_FONT = "RecordsVera"
if _FONT not in pdfmetrics.getRegisteredFontNames():
    pdfmetrics.registerFont(
        TTFont(_FONT, str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"))
    )


def _displayed_average(value: object) -> str:
    return str(value) if value is not None else "Not available"


def render_official_transcript_pdf(
    record: TranscriptRead,
    *,
    program_name: str,
    purpose: str,
    issued_at: datetime,
    verification_code: str,
) -> bytes:
    """Render an Official Transcript of Records PDF."""
    stream = BytesIO()
    doc = SimpleDocTemplate(
        stream,
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=82,
        bottomMargin=44,
        title="Official Transcript of Records",
        author="Polytechnic University of the Philippines",
    )
    body = ParagraphStyle("OfficialBody", fontName=_FONT, fontSize=8, leading=11)
    title_style = ParagraphStyle(
        "OfficialTitle", parent=body, fontSize=13, leading=17, alignment=TA_CENTER
    )
    heading = ParagraphStyle(
        "OfficialTerm",
        parent=body,
        fontSize=10,
        leading=14,
        spaceBefore=12,
    )

    def paragraph(value: object) -> Paragraph:
        return Paragraph(escape(str(value)), body)

    def page_frame(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont(_FONT, 11)
        canvas.setFillColor(colors.HexColor("#800000"))
        canvas.drawCentredString(
            A4[0] / 2, A4[1] - 28, "Polytechnic University of the Philippines"
        )
        canvas.setFillColor(colors.black)
        canvas.setFont(_FONT, 8)
        canvas.drawCentredString(
            A4[0] / 2, A4[1] - 43, "Office of the University Registrar"
        )
        canvas.drawString(
            36, A4[1] - 60, f"Student No.: {record.student.student_number}"
        )
        canvas.drawRightString(
            A4[0] - 36, A4[1] - 60, f"Issued: {issued_at.date().isoformat()}"
        )
        canvas.drawString(36, 23, f"Verification Code: {verification_code}")
        canvas.drawRightString(A4[0] - 36, 23, f"Page {document.page}")
        canvas.restoreState()

    story = [
        Paragraph("Official Transcript of Records", title_style),
        Spacer(1, 12),
        paragraph(f"Student: {record.student.full_name}"),
        paragraph(f"Student number: {record.student.student_number}"),
        paragraph(f"Program: {program_name}"),
        paragraph(f"Purpose: {purpose}"),
        Spacer(1, 8),
    ]
    if not record.terms:
        story.append(paragraph("No finalized marks are available."))
    for block in record.terms:
        label = f"{block.term.academic_year} / {block.term.semester}"
        if not block.completed:
            label += " (ongoing; excluded from cumulative GWA)"
        headers = [
            paragraph(v)
            for v in ["Code", "Course title", "Units", "Mark", "Status / deadline"]
        ]
        data = [[Paragraph(escape(label), heading), "", "", "", ""], headers]
        for course in block.courses:
            status = course.status
            if course.completion_deadline:
                status += f"; due {course.completion_deadline.date().isoformat()}"
            data.append(
                [
                    paragraph(v)
                    for v in [
                        course.code,
                        course.title,
                        course.units,
                        course.final_grade,
                        status,
                    ]
                ]
            )
        table = Table(
            data,
            colWidths=[65, doc.width - 262, 35, 40, 110],
            repeatRows=2,
            hAlign="LEFT",
        )
        table.setStyle(
            TableStyle(
                [
                    ("SPAN", (0, 0), (-1, 0)),
                    ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#eeeeee")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("GRID", (0, 1), (-1, -1), 0.3, colors.grey),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.extend([table, Spacer(1, 5)])
        summary = (
            f"Term GWA: {_displayed_average(block.gwa)}; "
            f"term units earned: {block.units_earned}; "
            f"running cumulative GWA: {_displayed_average(block.cumulative_gwa)}; "
            f"running units earned: {block.total_units_earned}"
        )
        story.append(KeepTogether([paragraph(summary), Spacer(1, 6)]))
    story.extend(
        [
            Spacer(1, 12),
            paragraph(
                "Cumulative GWA (completed terms): "
                f"{_displayed_average(record.cumulative_gwa)}"
            ),
            paragraph(
                "Total units earned (unique passed courses): "
                f"{record.total_units_earned}"
            ),
        ]
    )
    doc.build(story, onFirstPage=page_frame, onLaterPages=page_frame)
    return stream.getvalue()


def render_honorable_dismissal_pdf(
    *,
    student_name: str,
    student_number: str,
    program_name: str,
    purpose: str,
    issued_at: datetime,
    verification_code: str,
) -> bytes:
    """Render a Certificate of Honorable Dismissal PDF."""
    stream = BytesIO()
    doc = SimpleDocTemplate(
        stream,
        pagesize=A4,
        leftMargin=48,
        rightMargin=48,
        topMargin=90,
        bottomMargin=48,
        title="Certificate of Honorable Dismissal",
        author="Polytechnic University of the Philippines",
    )
    body = ParagraphStyle("DismissalBody", fontName=_FONT, fontSize=10, leading=16)
    title_style = ParagraphStyle(
        "DismissalTitle", parent=body, fontSize=15, leading=20, alignment=TA_CENTER
    )

    def paragraph(value: object) -> Paragraph:
        return Paragraph(escape(str(value)), body)

    def page_frame(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont(_FONT, 12)
        canvas.setFillColor(colors.HexColor("#800000"))
        canvas.drawCentredString(
            A4[0] / 2, A4[1] - 32, "Polytechnic University of the Philippines"
        )
        canvas.setFillColor(colors.black)
        canvas.setFont(_FONT, 9)
        canvas.drawCentredString(
            A4[0] / 2, A4[1] - 48, "Office of the University Registrar"
        )
        canvas.setFont(_FONT, 8)
        canvas.drawString(48, 24, f"Verification Code: {verification_code}")
        canvas.drawRightString(A4[0] - 48, 24, f"Page {document.page}")
        canvas.restoreState()

    story = [
        Paragraph("Certificate of Honorable Dismissal", title_style),
        Spacer(1, 24),
        paragraph(f"Date Issued: {issued_at.date().isoformat()}"),
        Spacer(1, 14),
        paragraph(
            f"This is to certify that {student_name} "
            f"(Student Number: {student_number}), "
            f"enrolled in {program_name}, is hereby granted Honorable Dismissal "
            "from the Polytechnic University of the Philippines."
        ),
        Spacer(1, 12),
        paragraph(
            "The student has settled all financial, academic, and disciplinary "
            "clearances as of the date of issuance."
        ),
        Spacer(1, 12),
        paragraph(f"Purpose: {purpose}"),
        Spacer(1, 24),
        paragraph(f"Verification Code: {verification_code}"),
    ]
    doc.build(story, onFirstPage=page_frame, onLaterPages=page_frame)
    return stream.getvalue()
