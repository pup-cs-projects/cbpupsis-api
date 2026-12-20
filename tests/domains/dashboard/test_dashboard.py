"""Acceptance and integration tests for FR-002 / US-101 Landing View Dashboard.

Validates AC-101.1 through AC-101.7, business rules BR-AUTH-005, BR-AUTH-007,
BR-STAT-003, BR-ENRL-001, Audit 2.3, bounded query count, partial failure resilience,
error scenarios, and performance.
"""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.dashboard import service as dashboard_service
from cbpupsis_database.models.academics import AcademicEvent, AcademicTerm
from cbpupsis_database.models.announcements import Announcement
from cbpupsis_database.models.audit import AuthAuditLog
from cbpupsis_database.models.billing import StudentBillingAccount
from cbpupsis_database.models.curriculum import (
    Course,
    Curriculum,
    CurriculumCourse,
    Program,
)
from cbpupsis_database.models.enrollment import (
    OverloadRequest,
    StudentCourseEnrollment,
    TermEnrollment,
)
from cbpupsis_database.models.grading import StudentTermGPA
from cbpupsis_database.models.iam import (
    Group,
    GroupPolicy,
    Permission,
    Policy,
    PolicyPermission,
    Role,
    UserGroup,
)
from cbpupsis_database.models.sections import CourseSection
from cbpupsis_database.models.users import StudentProfile, User, UserProfile
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.billing.exceptions import BillingAccountUnavailableError
from cbpupsis_shared.domains.grading.exceptions import GradeRecordUnavailableError
from cbpupsis_shared.domains.iam.constants import STUDENT_GROUP
from main import app
from scripts.seed_iam import GROUPS, POLICIES

DASHBOARD_URL = "/api/v1/student/dashboard"
LOGIN_URL = "/api/v1/auth/student/login"
TEST_PASSWORD = "StudentPassword123!"


async def _student_group_id(db: AsyncSession) -> int:
    """The student group, holding the dashboard grant the seed gives it."""
    group = await db.scalar(select(Group).where(Group.name == STUDENT_GROUP))
    if group is not None:
        return group.id
    group = Group(name=STUDENT_GROUP)
    policy = Policy(name="DashboardReader")
    permission = Permission(action="ReadDashboard", description="Read it")
    db.add_all([group, policy, permission])
    await db.flush()
    db.add_all(
        [
            PolicyPermission(policy_id=policy.id, permission_id=permission.id),
            GroupPolicy(group_id=group.id, policy_id=policy.id),
        ]
    )
    await db.flush()
    return group.id


async def _create_student(
    db: AsyncSession,
    *,
    student_number: str,
    first_name: str = "Juan",
    last_name: str = "Dela Cruz",
    email: str | None = None,
    program_id: uuid.UUID | None = None,
    curriculum_id: uuid.UUID | None = None,
    year_level: int = 3,
    enrollment_status: str = "ENROLLED",
    has_financial_hold: bool = False,
    has_academic_hold: bool = False,
    granted: bool = True,
) -> tuple[User, str]:
    """Helper to create a full student user and active session token."""
    email = email or f"student_{student_number.replace('-', '_')}@example.com"
    user = User(
        email=email,
        password_hash=hash_password(TEST_PASSWORD),
        is_active=True,
        display_name=f"{first_name} {last_name}",
    )
    db.add(user)
    await db.flush()
    if granted:
        db.add(UserGroup(user_id=user.id, group_id=await _student_group_id(db)))

    birthdate = date(2003, 5, 14)
    db.add(
        UserProfile(
            user_id=user.id,
            first_name=first_name,
            last_name=last_name,
            birthdate=birthdate,
        )
    )

    if program_id is None:
        prog = Program(
            code=f"BSCS_{str(uuid.uuid4())[:4]}",
            name="BS in Computer Science",
            department="Computer Science",
            total_units_required=Decimal("140.0"),
            is_active=True,
        )
        db.add(prog)
        await db.flush()
        program_id = prog.id

    db.add(
        StudentProfile(
            user_id=user.id,
            student_number=student_number,
            program_id=program_id,
            curriculum_id=curriculum_id,
            year_level=year_level,
            enrollment_status=enrollment_status,
            has_financial_hold=has_financial_hold,
            has_academic_hold=has_academic_hold,
        )
    )
    await db.commit()
    return user, TEST_PASSWORD


async def _current_term(db: AsyncSession) -> AcademicTerm:
    now = datetime.now(UTC)
    term = AcademicTerm(
        academic_year="2026-2027",
        semester="First Semester",
        start_date=now.date() - timedelta(days=30),
        end_date=now.date() + timedelta(days=90),
        is_current=True,
        regular_enrollment_start=now - timedelta(days=40),
        regular_enrollment_end=now - timedelta(days=30),
        add_drop_deadline=now - timedelta(days=20),
        grade_submission_deadline=now + timedelta(days=100),
    )
    db.add(term)
    await db.commit()
    return term


async def _get_student_headers(
    client: AsyncClient, student_number: str
) -> dict[str, str]:
    login_resp = await client.post(
        LOGIN_URL,
        json={
            "student_number": student_number,
            "birthdate": "2003-05-14",
            "password": TEST_PASSWORD,
        },
    )
    assert login_resp.status_code == 200, f"Login failed: {login_resp.text}"
    token = login_resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
class TestStudentDashboardAcceptanceCriteria:
    """Covers Acceptance Criteria AC-101.1 through AC-101.7."""

    async def test_ac_101_1_identity_block(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.1: A student holds a session | The dashboard is opened |

        Shows name, student number, programme, year level, enrollment status, term.
        """
        student_num = "2021-00456-MN-0"
        await _current_term(db)
        await _create_student(
            db,
            student_number=student_num,
            first_name="Juan A.",
            last_name="Dela Cruz",
            year_level=3,
            enrollment_status="ENROLLED",
        )
        headers = await _get_student_headers(client, student_num)

        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]

        student = data["student"]
        assert student["student_number"] == student_num
        assert "Juan A. Dela Cruz" in student["name"]
        assert student["programme"] == "BS in Computer Science"
        assert student["year_level"] == 3
        assert student["enrollment_status"] == "ENROLLED"
        assert data["current_term"]["semester"] is not None
        assert data["current_term"]["academic_year"] is not None

    async def test_ac_101_2_financial_hold(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.2: A student has an unresolved financial hold |

        Alert states hold, amount outstanding, and that it blocks enrollment.
        """
        student_num = "2021-00789-MN-0"
        user, _ = await _create_student(
            db,
            student_number=student_num,
            has_financial_hold=True,
        )

        term = AcademicTerm(
            academic_year="2025-2026",
            semester="Second Semester",
            start_date=date(2026, 1, 15),
            end_date=date(2026, 5, 30),
            is_current=True,
            regular_enrollment_start=datetime.now(UTC),
            regular_enrollment_end=datetime.now(UTC) + timedelta(days=10),
            add_drop_deadline=datetime.now(UTC) + timedelta(days=15),
            grade_submission_deadline=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(term)
        await db.flush()

        db.add(
            StudentBillingAccount(
                student_id=user.id,
                academic_term_id=term.id,
                gross_amount=Decimal("1250.00"),
                fhe_subsidy_amount=Decimal("0.00"),
                amount_paid=Decimal("0.00"),
                due_date=date(2026, 6, 30),
                payment_status="unpaid",
            )
        )
        await db.commit()

        headers = await _get_student_headers(client, student_num)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        holds = resp.json()["data"]["holds"]

        assert len(holds) == 1
        hold = holds[0]
        assert hold["type"] == "FINANCIAL"
        assert Decimal(hold["amount_outstanding"]) > Decimal("0")
        assert hold["blocks_enrollment"] is True
        assert hold["is_blocking"] is True
        assert "ENROLLMENT" in hold["blocks"]

    async def test_ac_101_3_probation_unit_reduction_and_no_suspension(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.3: Set standing to Probation, then GET dashboard |

        Probation carries unit_reduction 6, and never the value Suspension.
        """
        student_num = "2021-00999-MN-0"
        user, _ = await _create_student(db, student_number=student_num)

        term = AcademicTerm(
            academic_year="2025-2026",
            semester="First Semester",
            start_date=date(2025, 8, 15),
            end_date=date(2025, 12, 20),
            is_current=False,
            regular_enrollment_start=datetime.now(UTC) - timedelta(days=60),
            regular_enrollment_end=datetime.now(UTC) - timedelta(days=50),
            add_drop_deadline=datetime.now(UTC) - timedelta(days=40),
            grade_submission_deadline=datetime.now(UTC) - timedelta(days=10),
        )
        db.add(term)
        await db.flush()

        db.add(
            StudentTermGPA(
                student_id=user.id,
                academic_term_id=term.id,
                total_gpa_units=Decimal("18.0"),
                term_gpa=Decimal("3.25"),
                cumulative_gpa=Decimal("3.10"),
                academic_standing="Probation",
            )
        )
        await db.commit()

        headers = await _get_student_headers(client, student_num)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        standing = resp.json()["data"]["standing"]

        assert standing["value"] == "Probation"
        assert standing["unit_reduction"] == 6
        assert standing["appeal_available"] is True
        assert standing["value"] != "Suspension"

    async def test_ac_101_4_enrolled_units_and_computed_ceiling(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.4: Student enrolled in 23 units |

        Ceiling shown must be computed from curriculum plus overload, not a constant.
        """
        prog = Program(
            code="BSCS_2026",
            name="BS in Computer Science",
            department="Computer Science",
            total_units_required=Decimal("140.0"),
            is_active=True,
        )
        db.add(prog)
        await db.flush()

        curr = Curriculum(
            program_id=prog.id,
            curriculum_year="2025-2026",
            is_active=True,
        )
        db.add(curr)
        await db.flush()

        term = AcademicTerm(
            academic_year="2025-2026",
            semester="Second Semester",
            start_date=date(2026, 1, 15),
            end_date=date(2026, 5, 30),
            is_current=True,
            regular_enrollment_start=datetime.now(UTC) - timedelta(days=10),
            regular_enrollment_end=datetime.now(UTC) + timedelta(days=10),
            add_drop_deadline=datetime.now(UTC) + timedelta(days=15),
            grade_submission_deadline=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(term)
        await db.flush()

        # Create curriculum courses totaling 26 prescribed units
        courses = []
        for i in range(8):
            course = Course(
                course_code=f"CS10{i}",
                title=f"CS Course {i}",
                lecture_units=Decimal("4.0") if i in (5, 6) else Decimal("3.0"),
                lab_units=Decimal("0.0"),
                is_active=True,
            )
            db.add(course)
            courses.append(course)
        await db.flush()

        for c in courses:
            db.add(
                CurriculumCourse(
                    curriculum_id=curr.id,
                    course_id=c.id,
                    year_level=3,
                    semester="Second Semester",
                )
            )

        student_num = "2021-00230-MN-0"
        user, _ = await _create_student(
            db,
            student_number=student_num,
            program_id=prog.id,
            curriculum_id=curr.id,
            year_level=3,
        )

        # Term enrollment
        term_enrl = TermEnrollment(
            student_id=user.id,
            academic_term_id=term.id,
            enrollment_status="enrolled",
        )
        db.add(term_enrl)
        await db.flush()

        # Enroll student in exactly 23 units (7 courses of 3, 3, 3, 3, 3, 4, 4)
        c_23_units = courses[:7]  # 5*3 + 2*4 = 23 units
        for idx, c in enumerate(c_23_units):
            sec = CourseSection(
                academic_term_id=term.id,
                course_id=c.id,
                section_name=f"CS3A-{idx}",
                capacity=40,
                status="open",
            )
            db.add(sec)
            await db.flush()
            db.add(
                StudentCourseEnrollment(
                    term_enrollment_id=term_enrl.id,
                    academic_term_id=term.id,
                    section_id=sec.id,
                    status="enrolled",
                )
            )

        # Add approved overload of 3 units
        db.add(
            OverloadRequest(
                student_id=user.id,
                academic_term_id=term.id,
                requested_units=3,
                justification="Graduating senior",
                state="APPROVED",
            )
        )
        await db.commit()

        headers = await _get_student_headers(client, student_num)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        enrollment = resp.json()["data"]["enrollment"]

        assert Decimal(str(enrollment["enrolled_units"])) == Decimal("23")
        # prescribedLoad (26) + approvedOverload (3) - standingReduction (0) = 29
        assert Decimal(str(enrollment["effective_ceiling"])) == Decimal("29")
        assert Decimal(str(enrollment["unit_ceiling"])) == Decimal("29")
        assert enrollment["schedule_url"] == "/api/v1/student/schedule"

    async def test_ac_101_5_newly_admitted_student_empty_state(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.5: GET dashboard for newly admitted student with no history |

        Every panel shows explanatory empty state rather than a zero or error.
        """
        student_num = "2026-00001-MN-4"
        user, _ = await _create_student(
            db,
            student_number=student_num,
            first_name="Maria L.",
            last_name="Santos",
            year_level=1,
            enrollment_status="NOT_ENROLLED",
        )
        headers = await _get_student_headers(client, student_num)
        # Clear login audit logs to ensure clean zero-history state for new student
        await db.execute(delete(AuthAuditLog).where(AuthAuditLog.user_id == user.id))
        await db.commit()

        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]

        assert data["student"]["enrollment_status"] == "NOT_ENROLLED"
        assert data["holds"] == []
        assert data["standing"]["value"] == "Good Standing"
        assert data["standing"]["unit_reduction"] == 0
        assert data["periods"] == []
        assert data["announcements"] == []
        assert data["events"] == []
        assert data["recent_activity"] == []

        empty_states = data["empty_states"]
        assert empty_states["announcements"] == "No announcements at this time."
        assert empty_states["events"] == "No upcoming events on the academic calendar."
        assert (
            empty_states["recent_activity"]
            == "Your account activity will appear here once you begin using the portal."
        )

    async def test_ac_101_6_ownership_enforcement_and_no_data_leakage(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.6: Authenticate as student A and inspect the payload |

        Only that student's own data is served, and no other student id appears.
        Attempting to request student B's dashboard answers 404, never 403.
        """
        student_a = "2021-00001-MN-0"
        _user_a, _ = await _create_student(
            db, student_number=student_a, first_name="Student", last_name="Alpha"
        )

        student_b = "2021-00002-MN-0"
        user_b, _ = await _create_student(
            db, student_number=student_b, first_name="Student", last_name="Beta"
        )

        headers_a = await _get_student_headers(client, student_a)
        resp = await client.get(DASHBOARD_URL, headers=headers_a)
        assert resp.status_code == 200

        text_payload = resp.text
        assert student_a in text_payload
        assert student_b not in text_payload
        assert str(user_b.id) not in text_payload
        assert "Student Beta" not in text_payload

        # There is no path that takes another student's id.
        resp_probe = await client.get(
            f"/api/v1/student/{student_b}/dashboard", headers=headers_a
        )
        assert resp_probe.status_code == 404

    async def test_ac_101_7_periods_days_remaining(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-101.7: Open an enrollment period closing in 3 days, then GET dashboard |

        The period and its closing date are shown with days_remaining == 3.
        """
        now = datetime.now(UTC)
        closes_in_3_days = now + timedelta(days=3, hours=1)

        term = AcademicTerm(
            academic_year="2025-2026",
            semester="Summer Term",
            start_date=date(2026, 6, 20),
            end_date=date(2026, 7, 30),
            is_current=True,
            regular_enrollment_start=now - timedelta(days=2),
            regular_enrollment_end=closes_in_3_days,
            add_drop_deadline=closes_in_3_days + timedelta(days=7),
            grade_submission_deadline=closes_in_3_days + timedelta(days=20),
        )
        db.add(term)
        await db.commit()

        student_num = "2021-00333-MN-0"
        await _create_student(db, student_number=student_num)
        headers = await _get_student_headers(client, student_num)

        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        periods = resp.json()["data"]["periods"]

        enrl_period = next((p for p in periods if p["type"] == "ENROLLMENT"), None)
        assert enrl_period is not None
        assert enrl_period["is_open"] is True
        assert enrl_period["days_remaining"] == 3


@pytest.mark.asyncio
class TestNonFunctionalRequirementsAndArchitecture:
    """Covers bounded queries, no ceiling literal, no Suspension, and errors."""

    async def test_bounded_query_count_does_not_grow_with_history(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """Performance: Count the database queries behind one dashboard request.

        The count is fixed and does not grow with enrolled courses or rows.
        """
        student_small = "2021-00101-MN-0"
        _user_small, _ = await _create_student(db, student_number=student_small)

        term = AcademicTerm(
            academic_year="2025-2026",
            semester="First Semester",
            start_date=date(2025, 8, 15),
            end_date=date(2025, 12, 20),
            is_current=True,
            regular_enrollment_start=datetime.now(UTC),
            regular_enrollment_end=datetime.now(UTC) + timedelta(days=10),
            add_drop_deadline=datetime.now(UTC) + timedelta(days=15),
            grade_submission_deadline=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(term)
        await db.commit()

        headers_small = await _get_student_headers(client, student_small)

        query_count_small = 0

        def count_queries(
            _conn, _cursor, _statement, _parameters, _context, _executemany
        ):
            nonlocal query_count_small
            query_count_small += 1

        engine = db.bind
        event.listen(engine.sync_engine, "before_cursor_execute", count_queries)
        try:
            resp = await client.get(DASHBOARD_URL, headers=headers_small)
            assert resp.status_code == 200
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", count_queries)

        # Setup student with many enrolled courses and activity rows
        student_large = "2021-00102-MN-0"
        user_large, _ = await _create_student(db, student_number=student_large)

        term_enrl = TermEnrollment(
            student_id=user_large.id,
            academic_term_id=term.id,
            enrollment_status="enrolled",
        )
        db.add(term_enrl)
        await db.flush()

        # Add 15 courses and enrollments
        for i in range(15):
            c = Course(
                course_code=f"BIG{i}",
                title=f"Big Course {i}",
                lecture_units=Decimal("3.0"),
                lab_units=Decimal("0.0"),
                is_active=True,
            )
            db.add(c)
            await db.flush()
            sec = CourseSection(
                academic_term_id=term.id,
                course_id=c.id,
                section_name=f"SEC-{i}",
                capacity=50,
                status="open",
            )
            db.add(sec)
            await db.flush()
            db.add(
                StudentCourseEnrollment(
                    term_enrollment_id=term_enrl.id,
                    academic_term_id=term.id,
                    section_id=sec.id,
                    status="enrolled",
                )
            )

        # Add 30 auth audit logs
        for i in range(30):
            db.add(
                AuthAuditLog(
                    id=uuid.uuid4(),
                    user_id=user_large.id,
                    attempted_id=student_large,
                    success=True,
                    created_at=datetime.now(UTC) - timedelta(minutes=i),
                )
            )
        await db.commit()

        headers_large = await _get_student_headers(client, student_large)

        query_count_large = 0

        def count_queries_large(
            _conn, _cursor, _statement, _parameters, _context, _executemany
        ):
            nonlocal query_count_large
            query_count_large += 1

        event.listen(engine.sync_engine, "before_cursor_execute", count_queries_large)
        try:
            resp = await client.get(DASHBOARD_URL, headers=headers_large)
            assert resp.status_code == 200
        finally:
            event.remove(
                engine.sync_engine, "before_cursor_execute", count_queries_large
            )

        # Assert query count is bounded and does not grow with history
        assert query_count_large == query_count_small, (
            f"Query count scaled: small={query_count_small}, large={query_count_large}"
        )

    async def test_no_ceiling_literal_appears_in_dashboard_module(self) -> None:
        """Assert effectiveCeiling is computed and no ceiling literal appears."""
        module_path = Path(dashboard_service.__file__)
        tree = ast.parse(module_path.read_text(encoding="utf-8"))

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and "ceiling" in target.id.lower():
                        assert not isinstance(node.value, ast.Constant), (
                            f"Ceiling assigned constant literal: {ast.dump(node)}"
                        )

    async def test_standing_enumeration_contains_no_suspension(self) -> None:
        """Assert the standing enumeration contains no value named Suspension."""
        from cbpupsis_shared.domains.grading.service import STANDING_TIERS

        assert "Suspension" not in STANDING_TIERS
        assert "SUSPENSION" not in [s.upper() for s in STANDING_TIERS]

    async def test_partial_failure_resilience(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """AC-STU-001.13: a panel that fails says so; the rest still renders."""
        student_num = "2021-00555-MN-0"
        await _create_student(db, student_number=student_num)
        headers = await _get_student_headers(client, student_num)

        with patch(
            "cbpupsis_shared.domains.billing.client.get_student_holds_read_only",
            side_effect=BillingAccountUnavailableError(),
        ):
            resp = await client.get(DASHBOARD_URL, headers=headers)
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["student"]["student_number"] == student_num
            assert data["holds"] is None
            assert data["panel_errors"] == {
                "holds": "We could not check your holds right now."
            }
            assert data["standing"]["value"] == "Good Standing"

    async def test_error_scenarios(self, client: AsyncClient, db: AsyncSession) -> None:
        """Errors: 400 INVALID_INPUT and 401 UNAUTHORIZED."""
        student_num = "2021-00666-MN-0"
        await _create_student(db, student_number=student_num)
        headers = await _get_student_headers(client, student_num)

        # 1. 401 Unauthorized with no token
        unauth_resp = await client.get(DASHBOARD_URL)
        assert unauth_resp.status_code == 401

        # 2. 400 Invalid Input on limit out of range (> 50)
        invalid_limit = await client.get(
            f"{DASHBOARD_URL}?announcementLimit=99", headers=headers
        )
        assert invalid_limit.status_code == 400
        assert invalid_limit.json()["code"] == "INVALID_INPUT"

        # 3. 400 Invalid Input on limit < 1
        invalid_zero = await client.get(
            f"{DASHBOARD_URL}?eventLimit=0", headers=headers
        )
        assert invalid_zero.status_code == 400
        assert invalid_zero.json()["code"] == "INVALID_INPUT"

        # 4. 400 Invalid Input on malformed year
        invalid_year = await client.get(
            f"{DASHBOARD_URL}?year=2025/2026", headers=headers
        )
        assert invalid_year.status_code == 400
        assert invalid_year.json()["code"] == "INVALID_INPUT"


@pytest.mark.asyncio
class TestNothingIsMadeUp:
    """api#150: what could not be read is null with a message, never a value."""

    async def _data(self, client: AsyncClient, number: str) -> dict:
        headers = await _get_student_headers(client, number)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 200, resp.text
        return resp.json()["data"]

    async def test_ac_stu_001_2_no_term_is_null_with_a_message(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01001-MN-0"
        await _create_student(db, student_number=number)
        data = await self._data(client, number)
        assert data["current_term"] is None
        assert data["enrollment"] is None
        assert data["periods"] == data["events"] == []
        assert data["empty_states"]["current_term"]
        assert data["empty_states"]["enrollment"]
        assert data["panel_errors"] == {}

    async def test_ac_stu_001_3_zero_balance_is_shown_as_zero(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        """An office hold with nothing owed shows 0.00; no debt is invented."""
        number = "2021-01002-MN-0"
        await _create_student(
            db, student_number=number, has_financial_hold=True, has_academic_hold=True
        )
        holds = (await self._data(client, number))["holds"]
        assert [(h["type"], h["amount_outstanding"]) for h in holds] == [
            ("ACADEMIC", "0.00")
        ]

    async def test_ac_stu_001_4_no_curriculum_load_is_null_with_a_message(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01003-MN-0"
        await _current_term(db)
        await _create_student(db, student_number=number)
        data = await self._data(client, number)
        enrollment = data["enrollment"]
        assert enrollment["prescribed_load"] is None
        assert enrollment["effective_ceiling"] is None
        assert enrollment["unit_ceiling"] is None
        assert Decimal(enrollment["enrolled_units"]) == 0
        assert "no prescribed load" in data["empty_states"]["enrollment"]
        assert data["panel_errors"] == {}

    async def test_ac_stu_001_13_failed_standing_never_says_good_standing(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01004-MN-0"
        await _current_term(db)
        await _create_student(db, student_number=number)
        with patch(
            "cbpupsis_shared.domains.academic_standing.client."
            "get_student_scholastic_standing",
            side_effect=GradeRecordUnavailableError(),
        ):
            data = await self._data(client, number)
        assert data["standing"] is None
        # The unit ceiling depends on the standing, so it is unknown too.
        assert data["enrollment"] is None
        assert set(data["panel_errors"]) == {"standing", "enrollment"}

    async def test_ac_stu_001_13_failed_identity_never_says_year_one(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01005-MN-0"
        await _current_term(db)
        await _create_student(db, student_number=number)
        with patch(
            "cbpupsis_shared.domains.users.client.get_student_profile",
            return_value=None,
        ):
            data = await self._data(client, number)
        assert data["student"] is None
        assert data["holds"] is None
        assert data["enrollment"] is None
        assert set(data["panel_errors"]) == {"student", "holds", "enrollment"}

    async def test_ac_stu_001_13_failed_term_read_is_not_an_empty_term(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01006-MN-0"
        await _create_student(db, student_number=number)
        with patch(
            "cbpupsis_shared.domains.academics.client.get_current_term",
            side_effect=GradeRecordUnavailableError(),
        ):
            data = await self._data(client, number)
        assert data["current_term"] is None
        assert data["holds"] is None
        assert set(data["panel_errors"]) == {
            "current_term",
            "holds",
            "enrollment",
            "periods",
            "events",
        }
        assert data["empty_states"]["current_term"] is None
        assert data["empty_states"]["events"] is None

    async def test_ac_stu_001_13_unexpected_error_is_a_500(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-01007-MN-0"
        await _create_student(db, student_number=number)
        headers = await _get_student_headers(client, number)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        with patch(
            "cbpupsis_shared.domains.billing.client.get_student_holds_read_only",
            side_effect=RuntimeError("a bug"),
        ):
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 500
        assert "a bug" not in resp.text


@pytest.mark.asyncio
class TestOneGuardedPath:
    """api#171: one path, one permission, never cached, students' news only."""

    async def test_ac_stu_001_6_permission_is_required(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-02001-MN-0"
        await _create_student(db, student_number=number, granted=False)
        headers = await _get_student_headers(client, number)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.status_code == 403
        assert "standing" not in resp.text

    async def test_ac_stu_001_6_the_seed_grants_it_to_students(self) -> None:
        assert "DashboardReader" in GROUPS[STUDENT_GROUP]
        assert POLICIES["DashboardReader"] == ["ReadDashboard"]

    async def test_ac_stu_001_6_one_path_and_never_cached(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-02002-MN-0"
        await _create_student(db, student_number=number)
        headers = await _get_student_headers(client, number)
        resp = await client.get(DASHBOARD_URL, headers=headers)
        assert resp.headers["cache-control"] == "private, no-store"
        for old in ("me", number):
            gone = await client.get(f"/api/v1/student/{old}/dashboard", headers=headers)
            assert gone.status_code == 404

    async def test_ac_stu_001_8_only_current_student_announcements(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-02003-MN-0"
        user, _ = await _create_student(db, student_number=number)
        roles = {code: Role(code=code, name=code) for code in ("student", "faculty")}
        db.add_all(roles.values())
        await db.flush()
        now = datetime.now(UTC)
        for title, role, published in (
            ("Everyone", None, now - timedelta(days=1)),
            ("Students", roles["student"].id, now - timedelta(days=2)),
            ("Faculty only", roles["faculty"].id, now - timedelta(days=1)),
            ("Scheduled", None, now + timedelta(days=1)),
        ):
            db.add(
                Announcement(
                    author_id=user.id,
                    title=title,
                    content="Text",
                    target_role_id=role,
                    published_at=published,
                    created_at=now,
                )
            )
        await db.commit()
        headers = await _get_student_headers(client, number)
        data = (await client.get(DASHBOARD_URL, headers=headers)).json()["data"]
        titles = [row["title"] for row in data["announcements"]]
        assert titles == ["Everyone", "Students"]

    async def test_ac_stu_001_9_finished_events_are_left_out(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        number = "2021-02004-MN-0"
        await _create_student(db, student_number=number)
        term = await _current_term(db)
        today = datetime.now(ZoneInfo("Asia/Manila")).date()
        day = timedelta(days=1)
        for title, start, end in (
            ("Finished", today - 5 * day, today - day),
            ("Finished one day", today - day, None),
            ("Running", today - 3 * day, today),
            ("Coming", today + day, None),
        ):
            db.add(
                AcademicEvent(
                    academic_term_id=term.id,
                    title=title,
                    start_date=start,
                    end_date=end,
                    event_type="HOLIDAY",
                )
            )
        await db.commit()
        headers = await _get_student_headers(client, number)
        data = (await client.get(DASHBOARD_URL, headers=headers)).json()["data"]
        assert [row["title"] for row in data["events"]] == ["Running", "Coming"]
