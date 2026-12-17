"""Acceptance tests for US-RPT-002 (#199 / #200): academic performance reports.

Grade distribution, academic standing, and retention, each with a CSV and PDF
export, filtered to the caller's scope (Chair: department, Dean: college,
Registrar: all), with any group of 1 to 4 students shown as "fewer than 5".

The seeded world has two colleges. CCIS holds the Chair's department (program
BSCS) and a second department (program BSIT, the Dean's other program); CBA holds
program BSBA. All 26 students have 2026 student numbers:

* BSCS year 2: 7 students, section S1 of course C (marks 1.00, 1.75, 2.00, 3.00,
  5.00, INC, W); standings Good 4, Warning 1 1, Warning 2 1, Probation 1.
* BSCS year 3: 5 students (3 of them in section S2 of course C); Good 4, Warning 1 1.
* BSCS year 4: 4 students; Good 3, College Dropping 1.
* BSIT year 1: 5 students; Good 5.
* BSBA year 1: 5 students, section S3 of course O; Good 5.
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academic_standing import AcademicStandingRecord
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.curriculum import Course, Program
from cbpupsis_database.models.enrollment import (
    StudentCourseEnrollment,
    TermEnrollment,
)
from cbpupsis_database.models.grading import StudentGrade
from cbpupsis_database.models.iam import (
    Group,
    Permission,
    Policy,
    PolicyPermission,
    UserGroup,
    UserPolicy,
)
from cbpupsis_database.models.sections import CourseSection
from cbpupsis_database.models.users import (
    AdminPosition,
    AdminProfile,
    StudentProfile,
    User,
)
from cbpupsis_shared.domains.auth.constants import ROLE_ADMIN
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.auth.service.tokens import issue_role_session
from cbpupsis_shared.domains.iam.constants import ADMIN_GROUP, ADMIN_POSITION_POLICIES
from cbpupsis_shared.domains.reports.constants import READ_ACADEMIC_REPORT

BASE = "/api/v1/admin/reports"
GRADES_URL = f"{BASE}/grade-distribution"
STANDING_URL = f"{BASE}/standing"
RETENTION_URL = f"{BASE}/retention"
PASSWORD = "ReportPassword123!"

CCIS = "College of Computer and Information Sciences"
CBA = "College of Business Administration"
DCS = "Department of Computer Science"
DIT = "Department of Information Technology"
DBA = "Department of Business Administration"


# --------------------------------------------------------------------------- #
# Seeding                                                                     #
# --------------------------------------------------------------------------- #


async def _admin(
    db: AsyncSession,
    position: str,
    *,
    department: str | None = None,
    college: str | None = None,
    grant: bool = True,
) -> dict[str, str]:
    """An MFA-complete admin session, granted ReadAcademicReport when ``grant``."""
    user = User(
        email=f"{position}-{uuid.uuid4().hex[:8]}@example.com",
        full_name=f"Admin {position}",
        password_hash=hash_password(PASSWORD),
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    await db.flush()
    db.add(
        AdminProfile(
            user_id=user.id,
            position=position,
            department=department,
            college=college,
            is_active=True,
        )
    )
    group = await db.scalar(select(Group).where(Group.name == ADMIN_GROUP))
    if group is None:
        group = Group(name=ADMIN_GROUP)
        db.add(group)
        await db.flush()
    db.add(UserGroup(user_id=user.id, group_id=group.id))
    if grant:
        perm = await db.scalar(
            select(Permission).where(Permission.action == READ_ACADEMIC_REPORT)
        )
        policy = await db.scalar(
            select(Policy).where(Policy.name == "AcademicReportReader")
        )
        if perm is None:
            perm = Permission(action=READ_ACADEMIC_REPORT, description="test")
            policy = Policy(name="AcademicReportReader")
            db.add_all([perm, policy])
            await db.flush()
            db.add(PolicyPermission(policy_id=policy.id, permission_id=perm.id))
        db.add(UserPolicy(user_id=user.id, policy_id=policy.id))
    await db.commit()
    pair = await issue_role_session(
        db, user.id, role=ROLE_ADMIN, ip_address="127.0.0.1", mfa=True
    )
    return {"Authorization": f"Bearer {pair.access_token}"}


async def _term(db: AsyncSession, year: int, semester: str) -> AcademicTerm:
    term = AcademicTerm(
        academic_year=f"{year}-{year + 1}",
        semester=semester,
        start_date=date(year, 8, 1),
        end_date=date(year, 12, 15),
        regular_enrollment_start=datetime(year, 7, 1, tzinfo=UTC),
        regular_enrollment_end=datetime(year, 7, 31, tzinfo=UTC),
        add_drop_deadline=datetime(year, 8, 15, tzinfo=UTC),
        grade_submission_deadline=datetime(year, 12, 30, tzinfo=UTC),
        is_current=False,
    )
    db.add(term)
    await db.flush()
    return term


@dataclass
class World:
    term: AcademicTerm
    next_term: AcademicTerm
    empty_term: AcademicTerm
    course_c: Course
    course_o: Course
    sections: dict[str, CourseSection]
    students: dict[str, list[uuid.UUID]] = field(default_factory=dict)
    numbers: list[str] = field(default_factory=list)


class _Seeder:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.serial = 0

    async def program(self, code: str, department: str, college: str) -> Program:
        program = Program(
            code=code,
            name=f"Program {code}",
            department=department,
            college=college,
            total_units_required=Decimal("140.0"),
            is_active=True,
        )
        self.db.add(program)
        await self.db.flush()
        return program

    async def course(self, code: str, department: str, college: str) -> Course:
        course = Course(
            course_code=code,
            title=f"Course {code}",
            department=department,
            college=college,
            lecture_units=Decimal("3.0"),
            lab_units=Decimal("0.0"),
        )
        self.db.add(course)
        await self.db.flush()
        return course

    async def section(self, term: AcademicTerm, course: Course, name: str):
        section = CourseSection(
            academic_term_id=term.id,
            course_id=course.id,
            section_name=name,
            capacity=40,
        )
        self.db.add(section)
        await self.db.flush()
        return section

    async def student(
        self,
        program: Program,
        year_level: int,
        *,
        entry_year: int = 2026,
        admission_status: str = "REGULAR",
        status: str = "enrolled",
    ) -> tuple[uuid.UUID, str]:
        self.serial += 1
        user = User(
            email=f"student{self.serial}-{uuid.uuid4().hex[:6]}@example.com",
            full_name=f"Student Person {self.serial}",
            password_hash="x",
            is_active=True,
        )
        self.db.add(user)
        await self.db.flush()
        number = f"{entry_year}-{self.serial:05d}-MN-0"
        self.db.add(
            StudentProfile(
                user_id=user.id,
                student_number=number,
                program_id=program.id,
                year_level=year_level,
                enrollment_status=status,
                admission_status=admission_status,
            )
        )
        await self.db.flush()
        return user.id, number

    async def enroll(self, student_id: uuid.UUID, term: AcademicTerm) -> TermEnrollment:
        enrollment = TermEnrollment(
            student_id=student_id,
            academic_term_id=term.id,
            enrollment_status="enrolled",
        )
        self.db.add(enrollment)
        await self.db.flush()
        return enrollment

    async def grade(
        self, enrollment: TermEnrollment, section: CourseSection, mark: str
    ) -> None:
        item = StudentCourseEnrollment(
            term_enrollment_id=enrollment.id,
            academic_term_id=enrollment.academic_term_id,
            section_id=section.id,
        )
        self.db.add(item)
        await self.db.flush()
        self.db.add(
            StudentGrade(
                enrollment_item_id=item.id,
                final_grade=mark,
                is_draft=False,
                is_locked=True,
                submitted_at=datetime.now(UTC),
            )
        )

    def standing(self, student_id: uuid.UUID, term: AcademicTerm, tier: str) -> None:
        self.db.add(
            AcademicStandingRecord(
                student_id=student_id,
                academic_term_id=term.id,
                standing=tier,
                consequence="test",
            )
        )


async def _world(db: AsyncSession) -> World:
    seed = _Seeder(db)
    term = await _term(db, 2026, "FIRST_SEMESTER")
    next_term = await _term(db, 2027, "FIRST_SEMESTER")
    empty_term = await _term(db, 2028, "FIRST_SEMESTER")
    bscs = await seed.program("BSCS", DCS, CCIS)
    bsit = await seed.program("BSIT", DIT, CCIS)
    bsba = await seed.program("BSBA", DBA, CBA)
    course_c = await seed.course("CC101", DCS, CCIS)
    course_o = await seed.course("BA101", DBA, CBA)
    sections = {
        "S1": await seed.section(term, course_c, "BSCS 2-1"),
        "S2": await seed.section(term, course_c, "BSCS 3-1"),
        "S3": await seed.section(term, course_o, "BSBA 1-1"),
    }
    world = World(term, next_term, empty_term, course_c, course_o, sections)

    async def group(key, program, year, tiers, marks=None, section=None, **kw):
        ids = []
        for index, tier in enumerate(tiers):
            sid, number = await seed.student(
                program, year, **kw.get("extra", {}).get(index, {})
            )
            world.numbers.append(number)
            enrollment = await seed.enroll(sid, term)
            if marks is not None and index < len(marks):
                await seed.grade(enrollment, sections[section], marks[index])
            seed.standing(sid, term, tier)
            ids.append(sid)
        world.students[key] = ids

    good, w1, w2 = "Good Standing", "Warning Level 1", "Warning Level 2"
    await group(
        "bscs2",
        bscs,
        2,
        [good, good, good, good, w1, w2, "Probation"],
        marks=["1.00", "1.75", "2.00", "3.00", "5.00", "INC", "W"],
        section="S1",
        extra={0: {"admission_status": "SHIFTEE"}, 1: {"admission_status": "SHIFTEE"}},
    )
    await group(
        "bscs3",
        bscs,
        3,
        [good, good, good, good, w1],
        marks=["1.50", "2.00", "2.25"],
        section="S2",
        extra={4: {"status": "graduated"}},
    )
    await group(
        "bscs4",
        bscs,
        4,
        [good, good, good, "College Dropping"],
        extra={0: {"status": "dropped"}},
    )
    await group("bsit1", bsit, 1, [good] * 5)
    await group(
        "bsba1",
        bsba,
        1,
        [good] * 5,
        marks=["1.00", "1.25", "2.00", "2.50", "5.00"],
        section="S3",
    )
    # 20 of the 26 come back the next term: all but the BSBA cohort and one more.
    for key in ("bscs2", "bscs3", "bscs4", "bsit1"):
        for sid in world.students[key]:
            if sid != world.students["bscs4"][0]:
                await seed.enroll(sid, next_term)
    # A 2025 cohort of 3 students, all BSBA: too small to show.
    for _ in range(3):
        sid, _number = await seed.student(bsba, 2, entry_year=2025)
        await seed.enroll(sid, term)
    await db.commit()
    return world


def _section(body: dict, name: str) -> dict | None:
    return next((s for s in body["sections"] if s["sectionName"] == name), None)


def _row(body: dict, code: str, year: int) -> dict | None:
    return next(
        (
            r
            for r in body["rows"]
            if r["programCode"] == code and r["yearLevel"] == year
        ),
        None,
    )


def _term_row(body: dict, term_id: uuid.UUID) -> dict | None:
    return next((t for t in body["terms"] if t["termId"] == str(term_id)), None)


def _csv(response) -> list[list[str]]:
    return list(csv.reader(io.StringIO(response.content.decode("utf-8"))))


def _pdf_text(response) -> str:
    reader = PdfReader(io.BytesIO(response.content))
    text = " ".join((page.extract_text() or "") for page in reader.pages)
    return " ".join(text.split())


# --------------------------------------------------------------------------- #
# AC-RPT-002.1: grade distribution                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_1_grade_distribution_counts_each_mark_per_section(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_c.id)},
        headers=headers,
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["courseCode"] == "CC101"
    assert body["marks"][:12] == [
        "1.00", "1.25", "1.50", "1.75", "2.00", "2.25", "2.50", "2.75", "3.00",
        "5.00", "INC", "W",
    ]  # fmt: skip
    s1 = _section(body, "BSCS 2-1")
    assert s1 is not None and s1["suppressed"] is False
    assert s1["count"] == 7
    expected = {"1.00": 1, "1.75": 1, "2.00": 1, "3.00": 1, "5.00": 1, "INC": 1, "W": 1}
    assert s1["counts"] == {m: expected.get(m, 0) for m in body["marks"]}
    assert s1["sectionId"] == str(world.sections["S1"].id)
    assert _section(body, "BSCS 3-1") is not None


@pytest.mark.asyncio
async def test_ac_rpt_002_1_mean_counts_numeric_marks_and_pass_rate_counts_inc_and_w(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_c.id)},
        headers=headers,
    )

    s1 = _section(res.json(), "BSCS 2-1")
    # (1.00 + 1.75 + 2.00 + 3.00 + 5.00) / 5 and 4 passing of 7 graded.
    assert s1["mean"] == "2.55"
    assert s1["passRate"] == "57.14"


@pytest.mark.asyncio
async def test_ac_rpt_002_1_term_without_a_section_of_the_course_lists_none(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        GRADES_URL,
        params={
            "termId": str(world.empty_term.id),
            "courseId": str(world.course_c.id),
        },
        headers=headers,
    )

    assert res.status_code == 200, res.text
    assert res.json()["sections"] == []


# --------------------------------------------------------------------------- #
# AC-RPT-002.2: academic standing                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_2_standing_counts_per_tier_by_program_and_year_level(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["tiers"] == [
        "GOOD_STANDING",
        "WARNING_L1",
        "WARNING_L2",
        "PROBATION",
        "COLLEGE_DROPPING",
        "UNIVERSITY_DISMISSAL",
    ]
    row = _row(body, "BSCS", 2)
    assert row["count"] == 7 and row["suppressed"] is False
    assert row["tiers"] == {
        "GOOD_STANDING": 4,
        "WARNING_L1": 1,
        "WARNING_L2": 1,
        "PROBATION": 1,
        "COLLEGE_DROPPING": 0,
        "UNIVERSITY_DISMISSAL": 0,
    }
    assert row["programName"] == "Program BSCS"


@pytest.mark.asyncio
async def test_ac_rpt_002_2_standing_filters_by_program_code(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        STANDING_URL,
        params={"termId": str(world.term.id), "programCode": "bsit"},
        headers=headers,
    )

    assert res.status_code == 200, res.text
    assert {r["programCode"] for r in res.json()["rows"]} == {"BSIT"}


@pytest.mark.asyncio
async def test_ac_rpt_002_2_term_without_stored_standing_has_no_rows(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        STANDING_URL, params={"termId": str(world.empty_term.id)}, headers=headers
    )

    assert res.status_code == 200, res.text
    assert res.json()["rows"] == []


# --------------------------------------------------------------------------- #
# AC-RPT-002.3: retention                                                     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_3_retention_counts_enrolled_per_term_and_movements(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(RETENTION_URL, params={"entryYear": "2026"}, headers=headers)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["entryYear"] == 2026
    assert body["cohortSize"] == 26 and body["suppressed"] is False
    assert _term_row(body, world.term.id)["enrolled"] == 26
    assert _term_row(body, world.next_term.id)["enrolled"] == 20
    assert _term_row(body, world.empty_term.id)["enrolled"] == 0
    assert [t["termId"] for t in body["terms"]] == [
        str(world.term.id),
        str(world.next_term.id),
        str(world.empty_term.id),
    ]
    assert body["shifted"] == 2
    assert body["graduated"] == 1
    # One by status (dropped) and one by stored College Dropping standing.
    assert body["dropped"] == 2


@pytest.mark.asyncio
async def test_ac_rpt_002_3_entry_year_with_no_students_shows_nobody(
    client: AsyncClient, db: AsyncSession
) -> None:
    await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(RETENTION_URL, params={"entryYear": "1990"}, headers=headers)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["cohortSize"] == 0 and body["suppressed"] is False
    assert all(t["enrolled"] == 0 for t in body["terms"])
    assert (body["shifted"], body["dropped"], body["graduated"]) == (0, 0, 0)


# --------------------------------------------------------------------------- #
# AC-RPT-002.4: exports hold exactly the numbers on screen                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_4_grade_distribution_exports_match_the_report(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)
    params = {"termId": str(world.term.id), "courseId": str(world.course_c.id)}

    report = (await client.get(GRADES_URL, params=params, headers=headers)).json()
    csv_res = await client.get(
        f"{GRADES_URL}/export", params={**params, "format": "csv"}, headers=headers
    )
    pdf_res = await client.get(
        f"{GRADES_URL}/export", params={**params, "format": "pdf"}, headers=headers
    )

    assert csv_res.status_code == 200, csv_res.text
    assert csv_res.headers["content-type"].startswith("text/csv")
    lines = _csv(csv_res)
    head = lines[0]
    assert head == [
        "sectionId",
        "sectionName",
        "count",
        *report["marks"],
        "mean",
        "passRate",
    ]
    by_name = {line[1]: dict(zip(head, line, strict=True)) for line in lines[1:]}
    for section in report["sections"]:
        line = by_name[section["sectionName"]]
        if section["suppressed"]:
            assert line["count"] == "fewer than 5"
            assert all(line[m] == "" for m in report["marks"])
            continue
        assert line["count"] == str(section["count"])
        assert {m: int(line[m]) for m in report["marks"]} == section["counts"]
        assert line["mean"] == section["mean"]
        assert line["passRate"] == section["passRate"]
    assert len(lines) - 1 == len(report["sections"])

    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    assert pdf_res.content.startswith(b"%PDF")
    text = _pdf_text(pdf_res)
    assert "2.55" in text and "57.14" in text and "fewer than 5" in text


@pytest.mark.asyncio
async def test_ac_rpt_002_4_standing_and_retention_exports_match_the_reports(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    standing = (
        await client.get(
            STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
        )
    ).json()
    standing_csv = _csv(
        await client.get(
            f"{STANDING_URL}/export",
            params={"termId": str(world.term.id), "format": "csv"},
            headers=headers,
        )
    )
    head = standing_csv[0]
    assert head == [
        "programCode",
        "programName",
        "yearLevel",
        "count",
        *standing["tiers"],
    ]
    assert len(standing_csv) - 1 == len(standing["rows"])
    for row, line in zip(standing["rows"], standing_csv[1:], strict=True):
        cells = dict(zip(head, line, strict=True))
        assert (cells["programCode"], int(cells["yearLevel"])) == (
            row["programCode"],
            row["yearLevel"],
        )
        if row["suppressed"]:
            assert cells["count"] == "fewer than 5"
        else:
            assert cells["count"] == str(row["count"])
            assert {t: int(cells[t]) for t in standing["tiers"]} == row["tiers"]

    retention = (
        await client.get(RETENTION_URL, params={"entryYear": "2026"}, headers=headers)
    ).json()
    retention_res = await client.get(
        f"{RETENTION_URL}/export",
        params={"entryYear": "2026", "format": "csv"},
        headers=headers,
    )
    lines = _csv(retention_res)
    assert lines[0] == ["termId", "term", "enrolled"]
    by_term = {line[0]: line[2] for line in lines[1:] if line[0]}
    totals = {line[1]: line[2] for line in lines[1:] if not line[0]}
    for term in retention["terms"]:
        assert by_term[term["termId"]] == str(term["enrolled"])
    for key in ("cohortSize", "shifted", "dropped", "graduated"):
        assert totals[key] == str(retention[key])

    pdf = await client.get(
        f"{RETENTION_URL}/export",
        params={"entryYear": "2026", "format": "pdf"},
        headers=headers,
    )
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "Entry Year: 2026" in _pdf_text(pdf)


@pytest.mark.asyncio
async def test_ac_rpt_002_4_unknown_export_format_is_invalid_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        f"{GRADES_URL}/export",
        params={
            "termId": str(world.term.id),
            "courseId": str(world.course_c.id),
            "format": "xls",
        },
        headers=headers,
    )

    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_INPUT"


# --------------------------------------------------------------------------- #
# AC-RPT-002.5: scope, one test per role                                      #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_5_chair_sees_only_own_department(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.chairperson, department=DCS, college=CCIS)

    grades_c = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_c.id)},
        headers=headers,
    )
    grades_o = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_o.id)},
        headers=headers,
    )
    standing = await client.get(
        STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
    )
    retention = await client.get(
        RETENTION_URL, params={"entryYear": "2026"}, headers=headers
    )

    assert grades_c.status_code == 200
    assert {s["sectionName"] for s in grades_c.json()["sections"]} == {
        "BSCS 2-1",
        "BSCS 3-1",
    }
    assert grades_o.status_code == 200 and grades_o.json()["sections"] == []
    assert {r["programCode"] for r in standing.json()["rows"]} == {"BSCS"}
    assert retention.json()["cohortSize"] == 16


@pytest.mark.asyncio
async def test_ac_rpt_002_5_dean_sees_only_own_college(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.dean, college=CCIS)

    standing = await client.get(
        STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
    )
    grades_o = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_o.id)},
        headers=headers,
    )
    retention = await client.get(
        RETENTION_URL, params={"entryYear": "2026"}, headers=headers
    )

    assert standing.status_code == 200
    assert {r["programCode"] for r in standing.json()["rows"]} == {"BSCS", "BSIT"}
    assert grades_o.json()["sections"] == []
    assert retention.json()["cohortSize"] == 21


@pytest.mark.asyncio
async def test_ac_rpt_002_5_registrar_sees_every_college(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    standing = await client.get(
        STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
    )
    grades_o = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_o.id)},
        headers=headers,
    )

    assert {r["programCode"] for r in standing.json()["rows"]} == {
        "BSCS",
        "BSIT",
        "BSBA",
    }
    assert [s["sectionName"] for s in grades_o.json()["sections"]] == ["BSBA 1-1"]


@pytest.mark.asyncio
async def test_ac_rpt_002_5_finance_session_is_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    finance = await _admin(db, AdminPosition.finance, grant=False)
    # Even a stray grant does not let Finance read academic reports.
    granted_finance = await _admin(db, AdminPosition.finance, grant=True)

    for headers in (finance, granted_finance):
        for url, params in (
            (GRADES_URL, {"termId": world.term.id, "courseId": world.course_c.id}),
            (STANDING_URL, {"termId": world.term.id}),
            (RETENTION_URL, {"entryYear": 2026}),
            (f"{RETENTION_URL}/export", {"entryYear": 2026, "format": "csv"}),
        ):
            res = await client.get(url, params=params, headers=headers)
            assert res.status_code == 403, (url, res.text)
            assert res.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


def test_ac_rpt_002_5_report_grant_goes_to_chair_dean_and_registrar_only() -> None:
    for position in ("chairperson", "dean", "registrar"):
        assert "AcademicReportReader" in ADMIN_POSITION_POLICIES[position]
    assert "AcademicReportReader" not in ADMIN_POSITION_POLICIES["finance"]


# --------------------------------------------------------------------------- #
# AC-RPT-002.6: groups under 5 students are suppressed                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_6_section_of_three_is_shown_as_fewer_than_five(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    res = await client.get(
        GRADES_URL,
        params={"termId": str(world.term.id), "courseId": str(world.course_c.id)},
        headers=headers,
    )

    s2 = _section(res.json(), "BSCS 3-1")
    assert s2["suppressed"] is True
    assert s2["count"] is None and s2["counts"] is None
    assert s2["mean"] is None and s2["passRate"] is None


@pytest.mark.asyncio
async def test_ac_rpt_002_6_boundary_group_of_four_is_masked_and_five_is_shown(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    body = (
        await client.get(
            STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
        )
    ).json()

    four = _row(body, "BSCS", 4)
    assert four["suppressed"] is True
    assert four["count"] is None and four["tiers"] is None
    five = _row(body, "BSCS", 3)
    assert five["suppressed"] is False and five["count"] == 5
    assert five["tiers"]["GOOD_STANDING"] == 4 and five["tiers"]["WARNING_L1"] == 1

    small = (
        await client.get(RETENTION_URL, params={"entryYear": "2025"}, headers=headers)
    ).json()
    assert small["suppressed"] is True and small["cohortSize"] is None
    assert all(t["enrolled"] is None for t in small["terms"])
    assert small["shifted"] is None


# --------------------------------------------------------------------------- #
# Responses table                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_002_responses_unknown_ids_are_resource_not_found(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)
    unknown = str(uuid.uuid4())

    for url, params in (
        (GRADES_URL, {"termId": unknown, "courseId": str(world.course_c.id)}),
        (GRADES_URL, {"termId": str(world.term.id), "courseId": unknown}),
        (STANDING_URL, {"termId": unknown}),
        (STANDING_URL, {"termId": str(world.term.id), "programCode": "NOPE"}),
    ):
        res = await client.get(url, params=params, headers=headers)
        assert res.status_code == 404, (url, params, res.text)
        assert res.json()["code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_ac_rpt_002_responses_bad_query_values_are_invalid_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    for url, params in (
        (GRADES_URL, {"termId": "not-a-uuid", "courseId": str(uuid.uuid4())}),
        (GRADES_URL, {"termId": str(uuid.uuid4())}),
        (STANDING_URL, {}),
        (RETENTION_URL, {}),
        (RETENTION_URL, {"entryYear": "20x6"}),
        (RETENTION_URL, {"entryYear": "1800"}),
    ):
        res = await client.get(url, params=params, headers=headers)
        assert res.status_code == 400, (url, params, res.text)
        assert res.json()["code"] == "INVALID_INPUT"


@pytest.mark.asyncio
async def test_ac_rpt_002_responses_reports_hold_no_student_identity(
    client: AsyncClient, db: AsyncSession
) -> None:
    world = await _world(db)
    headers = await _admin(db, AdminPosition.registrar)

    bodies = [
        await client.get(
            GRADES_URL,
            params={"termId": str(world.term.id), "courseId": str(world.course_c.id)},
            headers=headers,
        ),
        await client.get(
            STANDING_URL, params={"termId": str(world.term.id)}, headers=headers
        ),
        await client.get(RETENTION_URL, params={"entryYear": "2026"}, headers=headers),
    ]
    student_ids = [str(s) for ids in world.students.values() for s in ids]
    for res in bodies:
        assert res.status_code == 200
        for value in (*world.numbers, *student_ids, "Student Person"):
            assert value not in res.text
