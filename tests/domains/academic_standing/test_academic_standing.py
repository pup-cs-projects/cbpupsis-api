"""Tests for US-ACAD-001 (AC-ACAD-001.1 to AC-ACAD-001.12)."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_database.models.academic_standing import (
    AcademicStandingAppeal,
    AcademicStandingRecord,
)
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.curriculum import (
    Course,
    Curriculum,
    CurriculumCourse,
    Program,
)
from cbpupsis_database.models.enrollment import (
    StudentCourseEnrollment,
    TermEnrollment,
)
from cbpupsis_database.models.grading import StudentGrade
from cbpupsis_database.models.notifications import Notification
from cbpupsis_database.models.outbox import OutboxMessage
from cbpupsis_database.models.sections import CourseSection, SectionSchedule
from cbpupsis_database.models.users import (
    AdminProfile,
    StudentProfile,
    User,
    UserProfile,
)
from cbpupsis_shared.domains.academic_standing.client import (
    compute_standing,
    evaluate_standing_tier,
    get_student_scholastic_standing,
    recompute_standing,
)
from cbpupsis_shared.domains.academic_standing.constants import (
    CREATE_STANDING_APPEAL,
    DECIDE_STANDING_APPEAL,
    READ_ACADEMIC_STANDING,
    READ_STANDING_APPEAL,
    STANDING_APPEAL_DECIDED_EVENT,
    STANDING_APPEAL_GRANTED_CONSEQUENCE,
    STANDING_EVALUATED_EVENT,
    STANDING_TIER_CHANGED_ACTION,
    StandingTier,
)
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.auth.constants import ROLE_ADMIN, ROLE_STUDENT
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.enrollment.constants import (
    CREATE_ENROLLMENT,
    READ_ENROLLMENT,
)
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    ADMIN_POSITION_POLICIES,
    CHAIR_GROUP,
    DEAN_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
)
from scripts.seed_iam import seed as seed_iam

STUDENT_STANDING_URL = "/api/v1/student/standing"
STUDENT_APPEALS_URL = "/api/v1/student/standing-appeals"
ADMIN_APPEALS_URL = "/api/v1/admin/standing-appeals"
ENROLLMENT_ELIGIBILITY_URL = "/api/v1/student/enrollment/eligibility"
ENROLLMENT_SUBMIT_URL = "/api/v1/student/enrollment/submit"


async def _grant(db: AsyncSession, user_id: uuid.UUID, *actions: str) -> None:
    from cbpupsis_database.models.iam import Group, Permission, Policy

    for action in actions:
        perm = await db.scalar(select(Permission).where(Permission.action == action))
        if perm is None:
            await iam_service.create_permission(db, action=action)
        policy = await db.scalar(
            select(Policy).where(Policy.name == f"test-policy-{action}")
        )
        if policy is None:
            policy = await iam_service.create_policy(
                db, name=f"test-policy-{action}", permission_actions=[action]
            )
        group = await db.scalar(
            select(Group).where(Group.name == f"test-group-{action}")
        )
        if group is None:
            group = await iam_service.create_group(db, name=f"test-group-{action}")
            await iam_service.attach_policy_to_group(db, group.id, policy.id)
        await iam_service.add_user_to_group(db, user_id, group.id)


async def _make_term(
    db: AsyncSession,
    *,
    year: str,
    semester: str,
    start: date,
    end: date,
    is_current: bool = False,
) -> AcademicTerm:
    now = datetime.now(UTC)
    term = AcademicTerm(
        academic_year=year,
        semester=semester,
        start_date=start,
        end_date=end,
        is_current=is_current,
        early_enrollment_start=now - timedelta(days=5),
        early_enrollment_end=now + timedelta(days=5),
        regular_enrollment_start=now - timedelta(days=5),
        regular_enrollment_end=now + timedelta(days=5),
        late_enrollment_end=now + timedelta(days=5),
        add_drop_deadline=now + timedelta(days=10),
        grade_submission_deadline=now + timedelta(days=20),
    )
    db.add(term)
    await db.flush()
    return term


async def _make_program_and_curriculum(
    db: AsyncSession,
    *,
    code: str,
    department: str,
    college: str,
) -> tuple[Program, Curriculum]:
    program = Program(
        code=code,
        name=f"BS {code}",
        department=department,
        college=college,
        total_units_required=Decimal("150.0"),
        is_active=True,
    )
    db.add(program)
    await db.flush()
    curriculum = Curriculum(
        program_id=program.id,
        curriculum_year="2024",
        is_active=True,
    )
    db.add(curriculum)
    await db.flush()
    return program, curriculum


async def _make_student(
    db: AsyncSession,
    *,
    number: str,
    program: Program,
    curriculum: Curriculum,
    email: str | None = None,
) -> User:
    user = User(
        email=email or f"{number.lower()}@iskolarngbayan.pup.edu.ph",
        password_hash=hash_password("StudentPass!123"),
        full_name=f"Student {number}",
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    await db.flush()
    db.add(
        UserProfile(
            user_id=user.id,
            first_name="Student",
            last_name=number,
            birthdate=date(2004, 1, 1),
            profile_completed=True,
        )
    )
    db.add(
        StudentProfile(
            user_id=user.id,
            student_number=number,
            program_id=program.id,
            curriculum_id=curriculum.id,
            year_level=1,
            enrollment_status="REGULAR",
        )
    )
    await db.flush()
    return user


async def _make_admin(
    db: AsyncSession,
    *,
    email: str,
    position: str,
    department: str | None,
    college: str | None,
) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        password_hash=hash_password("AdminPass!123"),
        full_name=f"{position.title()} User",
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
    from cbpupsis_database.models.iam import Group

    group_name = {
        "chairperson": CHAIR_GROUP,
        "dean": DEAN_GROUP,
        "registrar": REGISTRAR_GROUP,
    }[position]
    group = await db.scalar(select(Group).where(Group.name == group_name))
    if group is None:
        group = await iam_service.create_group(db, name=group_name)
    await iam_service.add_user_to_group(db, user.id, group.id)
    await db.commit()

    pair = await auth_service.issue_role_session(
        db,
        user.id,
        role=ROLE_ADMIN,
        mfa=True,
        claims={
            "position": position,
            "department_id": department,
            "college_id": college,
        },
        ip_address="127.0.0.1",
    )
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def _student_headers(db: AsyncSession, user: User) -> dict[str, str]:
    pair = await auth_service.issue_role_session(
        db,
        user.id,
        role=ROLE_STUDENT,
        ip_address="127.0.0.1",
    )
    return {"Authorization": f"Bearer {pair.access_token}"}


async def _enroll_with_grade(
    db: AsyncSession,
    *,
    student: User,
    term: AcademicTerm,
    course: Course,
    section_name: str,
    final_grade: str,
    submitted_at: datetime | None = None,
) -> StudentCourseEnrollment:
    section = CourseSection(
        academic_term_id=term.id,
        course_id=course.id,
        section_name=section_name,
        capacity=40,
        status="open",
    )
    db.add(section)
    await db.flush()
    te = await db.scalar(
        select(TermEnrollment).where(
            TermEnrollment.student_id == student.id,
            TermEnrollment.academic_term_id == term.id,
        )
    )
    if te is None:
        te = TermEnrollment(
            student_id=student.id,
            academic_term_id=term.id,
            enrollment_status="enrolled",
        )
        db.add(te)
        await db.flush()
    sce = StudentCourseEnrollment(
        term_enrollment_id=te.id,
        academic_term_id=term.id,
        section_id=section.id,
        status="enrolled",
    )
    db.add(sce)
    await db.flush()
    now = submitted_at or datetime.now(UTC)
    db.add(
        StudentGrade(
            enrollment_item_id=sce.id,
            final_grade=final_grade,
            is_draft=False,
            is_locked=True,
            submitted_at=now,
            inc_expires_at=(now + timedelta(days=365))
            if final_grade == "INC"
            else None,
        )
    )
    await db.flush()
    return sce


@pytest.mark.parametrize(
    ("pct", "expected"),
    [
        (Decimal("0.00"), StandingTier.GOOD),
        (Decimal("15.00"), StandingTier.WARNING_1),
        (Decimal("15.01"), StandingTier.WARNING_2),
        (Decimal("30.00"), StandingTier.WARNING_2),
        (Decimal("30.01"), StandingTier.PROBATION),
        (Decimal("50.00"), StandingTier.PROBATION),
        (Decimal("50.01"), StandingTier.COLLEGE_DROPPING),
        (Decimal("75.00"), StandingTier.COLLEGE_DROPPING),
        (Decimal("75.01"), StandingTier.UNIVERSITY_DISMISSAL),
    ],
)
async def test_ac_acad_001_2_standing_tier_boundaries(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    pct: Decimal,
    expected: StandingTier,
) -> None:
    """Boundaries, config thresholds, INC inclusion, and escalations hold."""
    assert evaluate_standing_tier(pct) == expected

    # Verify config-driven thresholds are read rather than hardcoded literals.
    monkeypatch.setattr(settings, "standing_warning_1_max_deficiency", Decimal("10.00"))
    assert evaluate_standing_tier(Decimal("12.00")) == StandingTier.WARNING_2
    monkeypatch.undo()

    # Escalation rules:
    # 1. Second successive warning -> Probation.
    assert (
        evaluate_standing_tier(
            Decimal("10.00"), prior_standing=StandingTier.WARNING_1.value
        )
        == StandingTier.PROBATION
    )
    assert (
        evaluate_standing_tier(
            Decimal("25.00"), prior_standing=StandingTier.WARNING_2.value
        )
        == StandingTier.PROBATION
    )
    # 2. Second successive probation (< 50.00) -> College Dropping.
    assert (
        evaluate_standing_tier(
            Decimal("40.00"), prior_standing=StandingTier.PROBATION.value
        )
        == StandingTier.COLLEGE_DROPPING
    )
    # 3. >= 50.00 while on Probation -> University Dismissal.
    assert (
        evaluate_standing_tier(
            Decimal("50.00"), prior_standing=StandingTier.PROBATION.value
        )
        == StandingTier.UNIVERSITY_DISMISSAL
    )
    assert (
        evaluate_standing_tier(
            Decimal("60.00"), prior_standing=StandingTier.PROBATION.value
        )
        == StandingTier.UNIVERSITY_DISMISSAL
    )

    # compute_standing includes INC and failed (5.00 / FAIL) units in deficiency %.
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00001-MN-0", program=program, curriculum=curriculum
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    c_pass = Course(
        course_code="CS101",
        title="Intro CS",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("6.0"),
        lab_units=Decimal("0.0"),
    )
    c_inc = Course(
        course_code="CS102",
        title="Discrete Math",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    c_fail = Course(
        course_code="CS103",
        title="Data Structures",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    db.add_all([c_pass, c_inc, c_fail])
    await db.flush()
    await _enroll_with_grade(
        db,
        student=student,
        term=term,
        course=c_pass,
        section_name="S1",
        final_grade="1.50",
    )
    await _enroll_with_grade(
        db,
        student=student,
        term=term,
        course=c_inc,
        section_name="S2",
        final_grade="INC",
    )
    await _enroll_with_grade(
        db,
        student=student,
        term=term,
        course=c_fail,
        section_name="S3",
        final_grade="5.00",
    )
    await db.commit()

    # 6 deficient units (3 INC + 3 5.00) out of 12 total = 50.00% -> Probation.
    computed = await compute_standing(db, student, term)
    assert computed.deficiency_percentage == Decimal("50.00")
    assert computed.standing == StandingTier.PROBATION
    assert computed.unit_reduction == 6


def test_ac_acad_001_1_tier_enum_has_six_values_and_no_suspension() -> None:
    """StandingTier has exactly 6 values and never includes Suspension."""
    values = [tier.value for tier in StandingTier]
    assert len(values) == 6
    assert values == [
        "Good Standing",
        "Warning Level 1",
        "Warning Level 2",
        "Probation",
        "College Dropping",
        "University Dismissal",
    ]
    assert "Suspension" not in values
    assert all("suspension" not in v.lower() for v in values)


async def test_recompute_standing_idempotent(db: AsyncSession) -> None:
    """Running recompute_standing twice yields identical rows and no extra audits."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSIT", department="Information Technology", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00002-MN-0", program=program, curriculum=curriculum
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    c1 = Course(
        course_code="IT101",
        title="Comp 1",
        department="Information Technology",
        college="CCIS",
        lecture_units=Decimal("9.0"),
        lab_units=Decimal("0.0"),
    )
    c2 = Course(
        course_code="IT102",
        title="Comp 2",
        department="Information Technology",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    db.add_all([c1, c2])
    await db.flush()
    await _enroll_with_grade(
        db,
        student=student,
        term=term,
        course=c1,
        section_name="IT-1",
        final_grade="1.75",
    )
    await _enroll_with_grade(
        db,
        student=student,
        term=term,
        course=c2,
        section_name="IT-2",
        final_grade="5.00",
    )
    await db.commit()

    first_run = await recompute_standing(
        db, term, computed_at=datetime(2025, 12, 20, 8, 0, tzinfo=UTC)
    )
    assert first_run.processed == 1
    assert first_run.tier_changes == 1

    first_rows = list(await db.scalars(select(AcademicStandingRecord)))
    assert len(first_rows) == 1
    first_id = first_rows[0].id
    first_computed_at = first_rows[0].computed_at

    second_run = await recompute_standing(
        db, term, computed_at=datetime(2025, 12, 21, 8, 0, tzinfo=UTC)
    )
    assert second_run.processed == 1
    assert second_run.tier_changes == 0

    second_rows = list(await db.scalars(select(AcademicStandingRecord)))
    assert len(second_rows) == 1
    assert second_rows[0].id == first_id
    assert second_rows[0].standing == StandingTier.WARNING_2.value
    assert second_rows[0].deficiency_percentage == Decimal("25.00")
    assert second_rows[0].computed_at == first_computed_at


async def test_recompute_standing_15000_students_performance(
    db: AsyncSession,
) -> None:
    """Recomputing standing for 15,000 seeded students finishes well under 4 hours."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    c1 = Course(
        course_code="CS201",
        title="Core 1",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    c2 = Course(
        course_code="CS202",
        title="Core 2",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    db.add_all([c1, c2])
    await db.flush()
    s1 = CourseSection(
        academic_term_id=term.id,
        course_id=c1.id,
        section_name="CS201-ALL",
        capacity=20000,
        status="open",
    )
    s2 = CourseSection(
        academic_term_id=term.id,
        course_id=c2.id,
        section_name="CS202-ALL",
        capacity=20000,
        status="open",
    )
    db.add_all([s1, s2])
    await db.flush()

    count = 15_000
    now = datetime.now(UTC)
    pw_hash = "$2b$12$placeholderhashfor15kbulkseed000000000000000000000000000"
    user_rows = []
    profile_rows = []
    te_rows = []
    sce_rows = []
    grade_rows = []
    for i in range(count):
        uid = uuid.uuid4()
        te_id = uuid.uuid4()
        sce1_id = uuid.uuid4()
        sce2_id = uuid.uuid4()
        user_rows.append(
            {
                "id": uid,
                "email": f"bulk{i}@example.com",
                "password_hash": pw_hash,
                "full_name": f"Student {i}",
                "is_active": True,
                "email_verified_at": now,
            }
        )
        profile_rows.append(
            {
                "user_id": uid,
                "student_number": f"2026-{i:05d}-MN-0",
                "program_id": program.id,
                "curriculum_id": curriculum.id,
                "year_level": 1,
                "enrollment_status": "REGULAR",
            }
        )
        te_rows.append(
            {
                "id": te_id,
                "student_id": uid,
                "academic_term_id": term.id,
                "enrollment_status": "enrolled",
                "cor_downloaded": False,
                "enrolled_at": now,
            }
        )
        sce_rows.append(
            {
                "id": sce1_id,
                "term_enrollment_id": te_id,
                "academic_term_id": term.id,
                "section_id": s1.id,
                "status": "enrolled",
                "created_at": now,
            }
        )
        sce_rows.append(
            {
                "id": sce2_id,
                "term_enrollment_id": te_id,
                "academic_term_id": term.id,
                "section_id": s2.id,
                "status": "enrolled",
                "created_at": now,
            }
        )
        grade_rows.append(
            {
                "id": uuid.uuid4(),
                "enrollment_item_id": sce1_id,
                "final_grade": "1.50",
                "is_draft": False,
                "is_locked": True,
                "submitted_at": now,
                "updated_at": now,
            }
        )
        grade_rows.append(
            {
                "id": uuid.uuid4(),
                "enrollment_item_id": sce2_id,
                "final_grade": "5.00" if i % 5 == 0 else "2.00",
                "is_draft": False,
                "is_locked": True,
                "submitted_at": now,
                "updated_at": now,
            }
        )

    for start in range(0, count, 2000):
        await db.execute(insert(User), user_rows[start : start + 2000])
        await db.execute(insert(StudentProfile), profile_rows[start : start + 2000])
        await db.execute(insert(TermEnrollment), te_rows[start : start + 2000])
    for start in range(0, len(sce_rows), 2000):
        await db.execute(
            insert(StudentCourseEnrollment), sce_rows[start : start + 2000]
        )
        await db.execute(insert(StudentGrade), grade_rows[start : start + 2000])
    await db.commit()

    started = time.perf_counter()
    result = await recompute_standing(db, term.id)
    elapsed = time.perf_counter() - started

    assert result.processed == count
    assert elapsed < 4 * 3600
    assert elapsed < 120, f"15,000-student recompute took {elapsed:.2f}s"


async def test_ac_acad_001_9_tier_change_writes_one_audit_row(db: AsyncSession) -> None:
    """Each standing tier change writes one audit row with old/new tier, date, pct."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00005-MN-0", program=program, curriculum=curriculum
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    c1 = Course(
        course_code="CS111",
        title="Course 1",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("9.0"),
        lab_units=Decimal("0.0"),
    )
    c2 = Course(
        course_code="CS112",
        title="Course 2",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    db.add_all([c1, c2])
    await db.flush()
    sce1 = await _enroll_with_grade(
        db, student=student, term=term, course=c1, section_name="S1", final_grade="1.50"
    )
    await _enroll_with_grade(
        db, student=student, term=term, course=c2, section_name="S2", final_grade="1.75"
    )
    await db.commit()

    t1 = datetime(2025, 12, 20, 10, 0, tzinfo=UTC)
    await recompute_standing(db, term.id, computed_at=t1)

    # Change c1 grade to 5.00 (9/12 = 75.00% -> College Dropping).
    grade1 = await db.scalar(
        select(StudentGrade).where(StudentGrade.enrollment_item_id == sce1.id)
    )
    assert grade1 is not None
    grade1.final_grade = "5.00"
    await db.commit()

    t2 = datetime(2025, 12, 22, 10, 0, tzinfo=UTC)
    res2 = await recompute_standing(db, term.id, computed_at=t2)
    assert res2.tier_changes == 1

    # Re-run with no change -> 0 new audit rows.
    res3 = await recompute_standing(db, term.id, computed_at=t2)
    assert res3.tier_changes == 0

    audits = list(
        await db.scalars(
            select(AuditEntry)
            .where(AuditEntry.action == STANDING_TIER_CHANGED_ACTION)
            .order_by(AuditEntry.occurred_at.asc())
        )
    )
    assert len(audits) == 2
    change = audits[1]
    assert change.payload["oldTier"] == StandingTier.GOOD.value
    assert change.payload["newTier"] == StandingTier.COLLEGE_DROPPING.value
    assert change.payload["computationDate"] == t2.isoformat()
    assert change.payload["deficiencyPercentage"] == "75.00"


async def test_ac_acad_001_8_get_student_standing_reads_stored_row_with_all_fields(
    client: AsyncClient, db: AsyncSession
) -> None:
    """GET /api/v1/student/standing reads stored row only and includes all fields."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00006-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, READ_ACADEMIC_STANDING)
    await db.commit()
    headers = await _student_headers(db, student)

    # No completed term yet -> deficiencyPercentage is null.
    empty_resp = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert empty_resp.status_code == 200, empty_resp.text
    empty_body = empty_resp.json()
    assert empty_body["standing"] == StandingTier.GOOD.value
    assert empty_body["unitReduction"] == 0
    assert empty_body["deficiencyPercentage"] is None
    assert empty_body["computedAt"] is None
    assert empty_body["consequence"]

    # Seed stored standing row directly (and verify grades aren't recomputed on GET).
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    c1 = Course(
        course_code="CS121",
        title="Algorithms",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
    )
    db.add(c1)
    await db.flush()
    await _enroll_with_grade(
        db, student=student, term=term, course=c1, section_name="A1", final_grade="1.25"
    )
    computed_at = datetime(2025, 12, 20, 9, 30, tzinfo=UTC)
    db.add(
        AcademicStandingRecord(
            student_id=student.id,
            academic_term_id=term.id,
            standing=StandingTier.WARNING_2.value,
            unit_reduction=3,
            deficiency_percentage=Decimal("25.00"),
            consequence=(
                "Academic warning level 2. Maximum enrollment load reduced by 3 units."
            ),
            computed_at=computed_at,
        )
    )
    await db.commit()

    stored_resp = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert stored_resp.status_code == 200, stored_resp.text
    body = stored_resp.json()
    assert body["standing"] == StandingTier.WARNING_2.value
    assert body["unitReduction"] == 3
    assert body["deficiencyPercentage"] == "25.00"
    assert body["computedAt"] is not None
    assert "3 units" in body["consequence"]


@pytest.mark.parametrize(
    "blocked_tier",
    [StandingTier.COLLEGE_DROPPING, StandingTier.UNIVERSITY_DISMISSAL],
)
async def test_ac_acad_001_5_enrollment_reduction_and_standing_blocked(
    client: AsyncClient, db: AsyncSession, blocked_tier: StandingTier
) -> None:
    """Warning 2/Probation reduce ceiling; Dropping/Dismissal block submit."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    prior_term = await _make_term(
        db,
        year="2025-2026",
        semester="Second Semester",
        start=date(2026, 1, 10),
        end=date(2026, 5, 20),
        is_current=False,
    )
    current_term = await _make_term(
        db,
        year="2026-2027",
        semester="First Semester",
        start=date(2026, 8, 1),
        end=date(2026, 12, 15),
        is_current=True,
    )
    course = Course(
        course_code="CS150",
        title="Systems",
        department="Computer Science",
        college="CCIS",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
        is_nstp=False,
    )
    db.add(course)
    await db.flush()
    db.add(
        CurriculumCourse(
            curriculum_id=curriculum.id,
            course_id=course.id,
            year_level=1,
            semester="First Semester",
        )
    )
    section = CourseSection(
        academic_term_id=current_term.id,
        course_id=course.id,
        section_name="BSCS 1-1",
        capacity=30,
        status="open",
    )
    db.add(section)
    await db.flush()
    db.add(
        SectionSchedule(
            section_id=section.id,
            day_of_week=0,
            start_time=dt_time(9, 0),
            end_time=dt_time(12, 0),
            room="S301",
            schedule_type="lecture",
        )
    )

    student = await _make_student(
        db, number="2026-00007-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, READ_ENROLLMENT, CREATE_ENROLLMENT)
    record = AcademicStandingRecord(
        student_id=student.id,
        academic_term_id=prior_term.id,
        standing=StandingTier.WARNING_2.value,
        unit_reduction=3,
        deficiency_percentage=Decimal("25.00"),
        consequence="Warning Level 2",
        computed_at=datetime.now(UTC),
    )
    db.add(record)
    await db.commit()
    headers = await _student_headers(db, student)

    w2 = await client.get(ENROLLMENT_ELIGIBILITY_URL, headers=headers)
    assert w2.status_code == 200, w2.text
    assert Decimal(w2.json()["standingReduction"]) == Decimal("3")

    record.standing = StandingTier.PROBATION.value
    record.unit_reduction = 6
    await db.commit()
    prob = await client.get(ENROLLMENT_ELIGIBILITY_URL, headers=headers)
    assert prob.status_code == 200, prob.text
    assert Decimal(prob.json()["standingReduction"]) == Decimal("6")

    record.standing = blocked_tier.value
    record.unit_reduction = 0
    await db.commit()
    blocked = await client.post(
        ENROLLMENT_SUBMIT_URL,
        headers=headers,
        json={
            "academicTermId": str(current_term.id),
            "sectionIds": [str(section.id)],
            "confirmation": True,
        },
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "ENROLL_STANDING_BLOCKED"


async def test_ac_acad_001_10_student_appeal_filing_and_listing(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Good Standing is refused 409; valid filing returns 201; duplicate open is 409."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    student = await _make_student(
        db, number="2026-00008-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, CREATE_STANDING_APPEAL, READ_STANDING_APPEAL)
    standing = AcademicStandingRecord(
        student_id=student.id,
        academic_term_id=term.id,
        standing=StandingTier.GOOD.value,
        unit_reduction=0,
        deficiency_percentage=Decimal("0.00"),
        consequence="Good standing",
        computed_at=datetime.now(UTC),
    )
    db.add(standing)
    await db.commit()
    headers = await _student_headers(db, student)

    refused_good = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={"term": str(term.id), "reason": "Requesting review"},
    )
    assert refused_good.status_code == 409, refused_good.text
    assert refused_good.json()["code"] == "ACAD_APPEAL_NOT_ALLOWED"

    standing.standing = StandingTier.COLLEGE_DROPPING.value
    standing.deficiency_percentage = Decimal("60.00")
    await db.commit()

    filed = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={
            "term": f"{term.academic_year}-{term.semester}",
            "reason": "Medical leave",
        },
    )
    assert filed.status_code == 201, filed.text
    filed_body = filed.json()
    assert filed_body["appealId"]
    assert filed_body["state"] == "PENDING_REVIEW"

    duplicate = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={"term": str(term.id), "reason": "Second filing"},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["code"] == "ACAD_APPEAL_ALREADY_OPEN"

    listed = await client.get(STUDENT_APPEALS_URL, headers=headers)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0]["appealId"] == filed_body["appealId"]


async def test_dean_decides_appeal_and_queues_notification(
    client: AsyncClient, db: AsyncSession, drain_outbox
) -> None:
    """Dean decides with remarks (422 empty, 409 decided) and queues 1 notice."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    student = await _make_student(
        db, number="2026-00009-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, CREATE_STANDING_APPEAL, READ_STANDING_APPEAL)
    db.add(
        AcademicStandingRecord(
            student_id=student.id,
            academic_term_id=term.id,
            standing=StandingTier.UNIVERSITY_DISMISSAL.value,
            unit_reduction=0,
            deficiency_percentage=Decimal("80.00"),
            consequence="University dismissal",
            computed_at=datetime.now(UTC),
        )
    )
    dean, dean_headers = await _make_admin(
        db,
        email="dean.ccis@example.com",
        position="dean",
        department=None,
        college="CCIS",
    )
    await _grant(db, dean.id, READ_STANDING_APPEAL, DECIDE_STANDING_APPEAL)
    await db.commit()

    student_headers = await _student_headers(db, student)
    created = await client.post(
        STUDENT_APPEALS_URL,
        headers=student_headers,
        json={"term": str(term.id), "reason": "Hospitalization documentation"},
    )
    assert created.status_code == 201
    appeal_id = created.json()["appealId"]

    empty_remarks = await client.patch(
        f"{ADMIN_APPEALS_URL}/{appeal_id}",
        headers=dean_headers,
        json={"decision": "GRANT", "remarks": "   "},
    )
    assert empty_remarks.status_code == 422, empty_remarks.text
    assert empty_remarks.json()["code"] == "DECISION_REMARKS_REQUIRED"

    decided = await client.patch(
        f"{ADMIN_APPEALS_URL}/{appeal_id}",
        headers=dean_headers,
        json={"decision": "GRANT", "remarks": "Approved for readmission."},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["state"] == "GRANTED"
    assert decided.json()["remarks"] == "Approved for readmission."

    already_decided = await client.patch(
        f"{ADMIN_APPEALS_URL}/{appeal_id}",
        headers=dean_headers,
        json={"decision": "DENY", "remarks": "Second attempt"},
    )
    assert already_decided.status_code == 409, already_decided.text
    assert already_decided.json()["code"] == "REQUEST_ALREADY_DECIDED"

    queued = list(
        await db.scalars(
            select(OutboxMessage).where(
                OutboxMessage.event_name == STANDING_APPEAL_DECIDED_EVENT
            )
        )
    )
    assert len(queued) == 1
    assert queued[0].payload["user_id"] == str(student.id)

    await drain_outbox()
    notices = list(
        await db.scalars(select(Notification).where(Notification.user_id == student.id))
    )
    assert len(notices) == 1
    assert "granted" in notices[0].title.lower()


async def test_ac_acad_001_12_admin_role_scopes_chair_dean_registrar(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Chair, Dean, and Registrar see own scope; Chair/Registrar PATCH get 403."""
    cs_prog, cs_curr = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    it_prog, it_curr = await _make_program_and_curriculum(
        db, code="BSIT", department="Information Technology", college="CCIS"
    )
    ce_prog, ce_curr = await _make_program_and_curriculum(
        db, code="BSCE", department="Civil Engineering", college="CE"
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )

    cs_student = await _make_student(
        db, number="2026-00010-MN-0", program=cs_prog, curriculum=cs_curr
    )
    it_student = await _make_student(
        db, number="2026-00011-MN-0", program=it_prog, curriculum=it_curr
    )
    ce_student = await _make_student(
        db, number="2026-00012-MN-0", program=ce_prog, curriculum=ce_curr
    )
    for st in (cs_student, it_student, ce_student):
        await _grant(db, st.id, CREATE_STANDING_APPEAL, READ_STANDING_APPEAL)
        db.add(
            AcademicStandingRecord(
                student_id=st.id,
                academic_term_id=term.id,
                standing=StandingTier.PROBATION.value,
                unit_reduction=6,
                deficiency_percentage=Decimal("40.00"),
                consequence="Probation",
                computed_at=datetime.now(UTC),
            )
        )

    cs_chair, cs_chair_headers = await _make_admin(
        db,
        email="chair.cs@example.com",
        position="chairperson",
        department="Computer Science",
        college="CCIS",
    )
    ccis_dean, ccis_dean_headers = await _make_admin(
        db,
        email="dean.ccis2@example.com",
        position="dean",
        department=None,
        college="CCIS",
    )
    registrar, registrar_headers = await _make_admin(
        db,
        email="registrar@example.com",
        position="registrar",
        department=None,
        college=None,
    )
    await _grant(db, cs_chair.id, READ_STANDING_APPEAL)
    await _grant(db, ccis_dean.id, READ_STANDING_APPEAL, DECIDE_STANDING_APPEAL)
    await _grant(db, registrar.id, READ_STANDING_APPEAL)
    await db.commit()

    cs_appeal_id = (
        await client.post(
            STUDENT_APPEALS_URL,
            headers=await _student_headers(db, cs_student),
            json={"term": str(term.id), "reason": "CS appeal"},
        )
    ).json()["appealId"]
    it_appeal_id = (
        await client.post(
            STUDENT_APPEALS_URL,
            headers=await _student_headers(db, it_student),
            json={"term": str(term.id), "reason": "IT appeal"},
        )
    ).json()["appealId"]
    ce_appeal_id = (
        await client.post(
            STUDENT_APPEALS_URL,
            headers=await _student_headers(db, ce_student),
            json={"term": str(term.id), "reason": "CE appeal"},
        )
    ).json()["appealId"]

    # Chair: own dept only; another dept's appeal -> 404; PATCH -> 403.
    chair_list = await client.get(ADMIN_APPEALS_URL, headers=cs_chair_headers)
    assert chair_list.status_code == 200
    assert {item["appealId"] for item in chair_list.json()} == {cs_appeal_id}

    chair_other = await client.get(
        f"{ADMIN_APPEALS_URL}/{it_appeal_id}", headers=cs_chair_headers
    )
    assert chair_other.status_code == 404
    assert chair_other.json()["code"] == "RESOURCE_NOT_FOUND"

    chair_patch = await client.patch(
        f"{ADMIN_APPEALS_URL}/{cs_appeal_id}",
        headers=cs_chair_headers,
        json={"decision": "GRANT", "remarks": "Should fail"},
    )
    assert chair_patch.status_code == 403

    # Dean: sees only own college (CS + IT); PATCH on another college (CE) -> 404.
    dean_list = await client.get(ADMIN_APPEALS_URL, headers=ccis_dean_headers)
    assert dean_list.status_code == 200
    assert {item["appealId"] for item in dean_list.json()} == {
        cs_appeal_id,
        it_appeal_id,
    }

    dean_other = await client.patch(
        f"{ADMIN_APPEALS_URL}/{ce_appeal_id}",
        headers=ccis_dean_headers,
        json={"decision": "DENY", "remarks": "Out of college"},
    )
    assert dean_other.status_code == 404
    assert dean_other.json()["code"] == "RESOURCE_NOT_FOUND"

    # Registrar: sees every appeal; PATCH -> 403.
    reg_list = await client.get(ADMIN_APPEALS_URL, headers=registrar_headers)
    assert reg_list.status_code == 200
    assert {item["appealId"] for item in reg_list.json()} == {
        cs_appeal_id,
        it_appeal_id,
        ce_appeal_id,
    }

    reg_patch = await client.patch(
        f"{ADMIN_APPEALS_URL}/{cs_appeal_id}",
        headers=registrar_headers,
        json={"decision": "GRANT", "remarks": "Should fail"},
    )
    assert reg_patch.status_code == 403


async def test_student_scope_other_student_returns_404(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Reading another student's standing or appeal answers 404 RESOURCE_NOT_FOUND."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    alice = await _make_student(
        db, number="2026-00020-MN-0", program=program, curriculum=curriculum
    )
    bob = await _make_student(
        db, number="2026-00021-MN-0", program=program, curriculum=curriculum
    )
    await _grant(
        db,
        alice.id,
        READ_ACADEMIC_STANDING,
        CREATE_STANDING_APPEAL,
        READ_STANDING_APPEAL,
    )
    await _grant(
        db,
        bob.id,
        READ_ACADEMIC_STANDING,
        CREATE_STANDING_APPEAL,
        READ_STANDING_APPEAL,
    )
    db.add(
        AcademicStandingRecord(
            student_id=alice.id,
            academic_term_id=term.id,
            standing=StandingTier.PROBATION.value,
            unit_reduction=6,
            deficiency_percentage=Decimal("40.00"),
            consequence="Probation",
            computed_at=datetime.now(UTC),
        )
    )
    await db.commit()

    alice_headers = await _student_headers(db, alice)
    bob_headers = await _student_headers(db, bob)

    appeal_id = (
        await client.post(
            STUDENT_APPEALS_URL,
            headers=alice_headers,
            json={"term": str(term.id), "reason": "Alice appeal"},
        )
    ).json()["appealId"]

    probe_standing = await client.get(
        f"{STUDENT_STANDING_URL}?studentId={alice.id}", headers=bob_headers
    )
    assert probe_standing.status_code == 404
    assert probe_standing.json()["code"] == "RESOURCE_NOT_FOUND"

    probe_appeal = await client.get(
        f"{STUDENT_APPEALS_URL}/{appeal_id}", headers=bob_headers
    )
    assert probe_appeal.status_code == 404
    assert probe_appeal.json()["code"] == "RESOURCE_NOT_FOUND"

    bob_list = await client.get(STUDENT_APPEALS_URL, headers=bob_headers)
    assert bob_list.status_code == 200
    assert bob_list.json() == []


async def test_standing_iam_permissions_seeded_and_granted(
    db: AsyncSession,
) -> None:
    """The four standing permissions are seeded and granted per the role table."""
    await seed_iam(db)
    await seed_iam(db)

    async def _group_actions(group_name: str) -> set[str]:
        groups = (await iam_service.list_groups(db)).items
        group = next(g for g in groups if g.name == group_name)
        user = User(
            email=f"perm-check-{group_name.lower()}@example.com",
            password_hash="not-a-real-hash-for-unit-check",
            full_name=group_name,
            is_active=True,
        )
        db.add(user)
        await db.flush()
        await iam_service.add_user_to_group(db, user.id, group.id)
        return await iam_service.get_effective_permissions(db, user.id)

    student_perms = await _group_actions(STUDENT_GROUP)
    assert {
        READ_ACADEMIC_STANDING,
        CREATE_STANDING_APPEAL,
        READ_STANDING_APPEAL,
    }.issubset(student_perms)
    assert DECIDE_STANDING_APPEAL not in student_perms

    chair_perms = await _group_actions(CHAIR_GROUP)
    assert READ_STANDING_APPEAL in chair_perms
    assert DECIDE_STANDING_APPEAL not in chair_perms

    dean_perms = await _group_actions(DEAN_GROUP)
    assert {READ_STANDING_APPEAL, DECIDE_STANDING_APPEAL}.issubset(dean_perms)

    registrar_perms = await _group_actions(REGISTRAR_GROUP)
    assert READ_STANDING_APPEAL in registrar_perms
    assert DECIDE_STANDING_APPEAL not in registrar_perms

    assert "StandingAppealReader" in ADMIN_POSITION_POLICIES["chairperson"]
    assert "StandingAppealAdmin" in ADMIN_POSITION_POLICIES["dean"]
    assert "StandingAppealReader" in ADMIN_POSITION_POLICIES["registrar"]


# --- Gap coverage: one test per remaining AC, plus the story's appeal rules ---


async def _grade_term(
    db: AsyncSession,
    *,
    student: User,
    term: AcademicTerm,
    grades: list[tuple[str, str]],
    prefix: str,
) -> None:
    """Enroll ``student`` in one course per ``(units, final_grade)`` pair."""
    for index, (units, final_grade) in enumerate(grades):
        course = Course(
            course_code=f"{prefix}{index}",
            title=f"{prefix} course {index}",
            department="Computer Science",
            college="CCIS",
            lecture_units=Decimal(units),
            lab_units=Decimal("0.0"),
        )
        db.add(course)
        await db.flush()
        await _enroll_with_grade(
            db,
            student=student,
            term=term,
            course=course,
            section_name=f"{prefix}-{index}",
            final_grade=final_grade,
        )


async def _two_terms(db: AsyncSession) -> tuple[AcademicTerm, AcademicTerm]:
    first = await _make_term(
        db,
        year="2025-2026",
        semester="First Semester",
        start=date(2025, 8, 1),
        end=date(2025, 12, 15),
    )
    second = await _make_term(
        db,
        year="2025-2026",
        semester="Second Semester",
        start=date(2026, 1, 10),
        end=date(2026, 5, 20),
    )
    return first, second


async def _stored(
    db: AsyncSession, student: User, term: AcademicTerm
) -> AcademicStandingRecord:
    row = await db.scalar(
        select(AcademicStandingRecord)
        .where(
            AcademicStandingRecord.student_id == student.id,
            AcademicStandingRecord.academic_term_id == term.id,
        )
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


async def test_ac_acad_001_3_warning_level_2_counts_inc_and_reduces_3_units(
    db: AsyncSession,
) -> None:
    """Failed or Inc units over 15.00 up to 30.00 percent give Warning Level 2."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00031-MN-0", program=program, curriculum=curriculum
    )
    term, _ = await _two_terms(db)
    # 3 INC units out of 12 = 25.00 percent.
    await _grade_term(
        db,
        student=student,
        term=term,
        grades=[("9.0", "1.75"), ("3.0", "INC")],
        prefix="W2A",
    )
    await db.commit()

    await recompute_standing(db, term.id)

    row = await _stored(db, student, term)
    assert row.standing == StandingTier.WARNING_2.value
    assert row.deficiency_percentage == Decimal("25.00")
    assert row.unit_reduction == 3


async def test_ac_acad_001_4_second_successive_warning_gives_probation(
    db: AsyncSession,
) -> None:
    """A second successive warning is Probation, with the 6-unit reduction."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00032-MN-0", program=program, curriculum=curriculum
    )
    first, second = await _two_terms(db)
    # 10.00 percent each term: Warning Level 1 on its own.
    await _grade_term(
        db,
        student=student,
        term=first,
        grades=[("9.0", "2.00"), ("1.0", "5.00")],
        prefix="PRA",
    )
    await _grade_term(
        db,
        student=student,
        term=second,
        grades=[("9.0", "2.00"), ("1.0", "5.00")],
        prefix="PRB",
    )
    await db.commit()

    await recompute_standing(db, first.id)
    assert (await _stored(db, student, first)).standing == StandingTier.WARNING_1.value

    await recompute_standing(db, second.id)
    row = await _stored(db, student, second)
    assert row.deficiency_percentage == Decimal("10.00")
    assert row.standing == StandingTier.PROBATION.value
    assert row.unit_reduction == 6


async def test_ac_acad_001_5_second_successive_probation_gives_college_dropping(
    db: AsyncSession,
) -> None:
    """Probation-range deficiency while already on Probation is College Dropping."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00033-MN-0", program=program, curriculum=curriculum
    )
    first, second = await _two_terms(db)
    # 40.00 percent each term: Probation on its own.
    await _grade_term(
        db,
        student=student,
        term=first,
        grades=[("6.0", "2.00"), ("4.0", "5.00")],
        prefix="CDA",
    )
    await _grade_term(
        db,
        student=student,
        term=second,
        grades=[("6.0", "2.00"), ("4.0", "5.00")],
        prefix="CDB",
    )
    await db.commit()

    await recompute_standing(db, first.id)
    assert (await _stored(db, student, first)).standing == StandingTier.PROBATION.value

    await recompute_standing(db, second.id)
    row = await _stored(db, student, second)
    assert row.standing == StandingTier.COLLEGE_DROPPING.value
    assert row.unit_reduction == 0
    blocked = await get_student_scholastic_standing(db, student.id)
    assert blocked.value == StandingTier.COLLEGE_DROPPING.value


async def test_ac_acad_001_6_fifty_percent_on_probation_gives_dismissal(
    db: AsyncSession,
) -> None:
    """50.00 percent (inclusive) while on Probation is University Dismissal."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00034-MN-0", program=program, curriculum=curriculum
    )
    first, second = await _two_terms(db)
    await _grade_term(
        db,
        student=student,
        term=first,
        grades=[("6.0", "2.00"), ("4.0", "5.00")],
        prefix="UDA",
    )
    # 6 failed units out of 12 = 50.00 percent: Probation on its own.
    await _grade_term(
        db,
        student=student,
        term=second,
        grades=[("6.0", "2.00"), ("6.0", "5.00")],
        prefix="UDB",
    )
    await db.commit()

    await recompute_standing(db, first.id)
    await recompute_standing(db, second.id)

    row = await _stored(db, student, second)
    assert row.deficiency_percentage == Decimal("50.00")
    assert row.standing == StandingTier.UNIVERSITY_DISMISSAL.value
    assert row.unit_reduction == 0


async def test_ac_acad_001_7_probation_student_passing_every_unit_recovers(
    client: AsyncClient, db: AsyncSession
) -> None:
    """A student on Probation who passes every unit next term is Good Standing."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00035-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, READ_ACADEMIC_STANDING)
    first, second = await _two_terms(db)
    await _grade_term(
        db,
        student=student,
        term=first,
        grades=[("6.0", "2.00"), ("4.0", "5.00")],
        prefix="RCA",
    )
    await _grade_term(
        db,
        student=student,
        term=second,
        grades=[("6.0", "1.50"), ("4.0", "2.25")],
        prefix="RCB",
    )
    await db.commit()

    await recompute_standing(db, first.id)
    assert (await _stored(db, student, first)).standing == StandingTier.PROBATION.value

    await recompute_standing(db, second.id)
    row = await _stored(db, student, second)
    assert row.standing == StandingTier.GOOD.value
    assert row.unit_reduction == 0

    resp = await client.get(
        STUDENT_STANDING_URL, headers=await _student_headers(db, student)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["standing"] == StandingTier.GOOD.value
    assert resp.json()["unitReduction"] == 0


async def test_ac_acad_001_10_warning_level_1_cannot_appeal(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Warning Level 1 is not a restricting standing: 409 ACAD_APPEAL_NOT_ALLOWED."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term, _ = await _two_terms(db)
    student = await _make_student(
        db, number="2026-00036-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, CREATE_STANDING_APPEAL, READ_STANDING_APPEAL)
    standing = AcademicStandingRecord(
        student_id=student.id,
        academic_term_id=term.id,
        standing=StandingTier.WARNING_1.value,
        unit_reduction=0,
        deficiency_percentage=Decimal("10.00"),
        consequence="Warning Level 1",
        computed_at=datetime.now(UTC),
    )
    db.add(standing)
    await db.commit()
    headers = await _student_headers(db, student)

    refused = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={"term": str(term.id), "reason": "Requesting review"},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "ACAD_APPEAL_NOT_ALLOWED"

    # Warning Level 2 is the lowest restricting tier, so it can be appealed.
    standing.standing = StandingTier.WARNING_2.value
    standing.unit_reduction = 3
    standing.deficiency_percentage = Decimal("20.00")
    await db.commit()
    filed = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={"term": str(term.id), "reason": "Requesting review"},
    )
    assert filed.status_code == 201, filed.text
    assert filed.json()["state"] == "PENDING_REVIEW"


async def test_ac_acad_001_11_zero_deficiency_is_good_standing_without_reduction(
    db: AsyncSession,
) -> None:
    """A completed term with 0 percent deficiency is Good Standing, reduction 0."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00037-MN-0", program=program, curriculum=curriculum
    )
    term, _ = await _two_terms(db)
    await _grade_term(
        db,
        student=student,
        term=term,
        grades=[("3.0", "1.00"), ("3.0", "3.00")],
        prefix="ZDA",
    )
    await db.commit()

    computed = await compute_standing(db, student, term)
    assert computed.deficiency_percentage == Decimal("0.00")
    assert computed.standing == StandingTier.GOOD
    assert computed.unit_reduction == 0

    await recompute_standing(db, term.id)
    row = await _stored(db, student, term)
    assert row.standing == StandingTier.GOOD.value
    assert row.unit_reduction == 0
    assert row.deficiency_percentage == Decimal("0.00")


@pytest.mark.parametrize(
    ("tier", "reduction"),
    [
        (StandingTier.PROBATION, 6),
        (StandingTier.COLLEGE_DROPPING, 0),
        (StandingTier.UNIVERSITY_DISMISSAL, 0),
    ],
)
async def test_granted_appeal_lifts_restriction_and_pending_lifts_nothing(
    db: AsyncSession, tier: StandingTier, reduction: int
) -> None:
    """A pending appeal keeps the restriction; a granted appeal lifts it."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term, _ = await _two_terms(db)
    student = await _make_student(
        db, number="2026-00038-MN-0", program=program, curriculum=curriculum
    )
    db.add(
        AcademicStandingRecord(
            student_id=student.id,
            academic_term_id=term.id,
            standing=tier.value,
            unit_reduction=reduction,
            deficiency_percentage=Decimal("60.00"),
            consequence=tier.value,
            computed_at=datetime.now(UTC),
        )
    )
    appeal = AcademicStandingAppeal(
        student_id=student.id,
        academic_term_id=term.id,
        current_standing=tier.value,
        appeal_reason="Medical leave",
        details="Medical leave",
        status="PENDING_REVIEW",
        created_at=datetime.now(UTC),
    )
    db.add(appeal)
    await db.commit()

    pending = await get_student_scholastic_standing(db, student.id)
    assert pending.value == tier.value
    assert pending.unit_reduction == reduction

    appeal.status = "DENIED"
    await db.commit()
    denied = await get_student_scholastic_standing(db, student.id)
    assert denied.value == tier.value
    assert denied.unit_reduction == reduction

    appeal.status = "GRANTED"
    await db.commit()
    granted = await get_student_scholastic_standing(db, student.id)
    assert granted.value == StandingTier.GOOD.value
    assert granted.unit_reduction == 0
    assert granted.appeal_available is False


async def test_ac_acad_001_10_standing_reports_appeal_availability(
    client: AsyncClient, db: AsyncSession
) -> None:
    """appealAvailable is true only for a restricting tier with no open appeal."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term, _ = await _two_terms(db)
    student = await _make_student(
        db, number="2026-00039-MN-0", program=program, curriculum=curriculum
    )
    await _grant(
        db,
        student.id,
        READ_ACADEMIC_STANDING,
        CREATE_STANDING_APPEAL,
        READ_STANDING_APPEAL,
    )
    await db.commit()
    headers = await _student_headers(db, student)

    # No completed term: Good Standing, nothing to appeal.
    first = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["appealAvailable"] is False

    standing = AcademicStandingRecord(
        student_id=student.id,
        academic_term_id=term.id,
        standing=StandingTier.WARNING_1.value,
        unit_reduction=0,
        deficiency_percentage=Decimal("10.00"),
        consequence="Warning Level 1",
        computed_at=datetime.now(UTC),
    )
    db.add(standing)
    await db.commit()
    warning_1 = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert warning_1.json()["appealAvailable"] is False

    standing.standing = StandingTier.WARNING_2.value
    standing.unit_reduction = 3
    standing.deficiency_percentage = Decimal("20.00")
    await db.commit()
    warning_2 = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert warning_2.json()["appealAvailable"] is True
    assert (await get_student_scholastic_standing(db, student.id)).appeal_available

    filed = await client.post(
        STUDENT_APPEALS_URL,
        headers=headers,
        json={"term": str(term.id), "reason": "Requesting review"},
    )
    assert filed.status_code == 201, filed.text
    open_appeal = await client.get(STUDENT_STANDING_URL, headers=headers)
    assert open_appeal.json()["appealAvailable"] is False
    scholastic = await get_student_scholastic_standing(db, student.id)
    assert scholastic.appeal_available is False


@pytest.mark.parametrize(
    ("tier", "reduction"),
    [
        (StandingTier.PROBATION, 6),
        (StandingTier.COLLEGE_DROPPING, 0),
    ],
)
async def test_ac_acad_001_8_get_standing_applies_appeal_state(
    client: AsyncClient, db: AsyncSession, tier: StandingTier, reduction: int
) -> None:
    """GET /student/standing keeps the stored tier until the Dean grants."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    term, _ = await _two_terms(db)
    student = await _make_student(
        db, number="2026-00040-MN-0", program=program, curriculum=curriculum
    )
    await _grant(db, student.id, READ_ACADEMIC_STANDING)
    db.add(
        AcademicStandingRecord(
            student_id=student.id,
            academic_term_id=term.id,
            standing=tier.value,
            unit_reduction=reduction,
            deficiency_percentage=Decimal("60.00"),
            consequence=tier.value,
            computed_at=datetime.now(UTC),
        )
    )
    appeal = AcademicStandingAppeal(
        student_id=student.id,
        academic_term_id=term.id,
        current_standing=tier.value,
        appeal_reason="Medical leave",
        details="Medical leave",
        status="PENDING_REVIEW",
        created_at=datetime.now(UTC),
    )
    db.add(appeal)
    await db.commit()
    headers = await _student_headers(db, student)

    pending = (await client.get(STUDENT_STANDING_URL, headers=headers)).json()
    assert pending["standing"] == tier.value
    assert pending["unitReduction"] == reduction
    assert pending["appealAvailable"] is False

    appeal.status = "DENIED"
    await db.commit()
    denied = (await client.get(STUDENT_STANDING_URL, headers=headers)).json()
    assert denied["standing"] == tier.value
    assert denied["unitReduction"] == reduction
    assert denied["appealAvailable"] is True

    appeal.status = "GRANTED"
    await db.commit()
    granted = (await client.get(STUDENT_STANDING_URL, headers=headers)).json()
    assert granted["standing"] == StandingTier.GOOD.value
    assert granted["unitReduction"] == 0
    assert granted["appealAvailable"] is False
    assert granted["consequence"] == STANDING_APPEAL_GRANTED_CONSEQUENCE
    # The stored computation itself is not rewritten.
    assert granted["deficiencyPercentage"] == "60.00"


async def test_tier_change_emails_the_standing_once_without_marks(
    db: AsyncSession, drain_outbox, sent_emails
) -> None:
    """Email template 10: a non-Good tier is emailed once, with no mark or pct."""
    program, curriculum = await _make_program_and_curriculum(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student = await _make_student(
        db, number="2026-00091-MN-0", program=program, curriculum=curriculum
    )
    term, _ = await _two_terms(db)
    await _grade_term(
        db,
        student=student,
        term=term,
        grades=[("9.0", "1.75"), ("3.0", "INC")],
        prefix="EML",
    )
    await db.commit()

    await recompute_standing(db, term.id)
    await recompute_standing(db, term.id)

    events = list(
        await db.scalars(
            select(OutboxMessage).where(
                OutboxMessage.event_name == STANDING_EVALUATED_EVENT
            )
        )
    )
    assert len(events) == 1
    assert events[0].payload["standing"] == StandingTier.WARNING_2.value
    assert events[0].payload["appealable"] is True

    await drain_outbox()
    [mail] = [m for m in sent_emails if "Academic Standing" in m["subject"]]
    assert mail["subject"] == (
        "[CBPUPSIS] Academic Standing Evaluation: Warning Level 2"
    )
    assert "reduced by 3 units" in mail["body"]
    for leaked in ("25.00", "1.75", "GPA"):
        assert leaked not in mail["body"]
