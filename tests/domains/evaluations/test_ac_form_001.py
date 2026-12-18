"""US-FORM-001 acceptance tests: anonymous faculty evaluations (issue #109).

Every caller signs in through a real server-side session, so the permission,
role, MFA and scope checks run exactly as in production.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from cbpupsis_database.base import Base
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.auth import UserActiveSession
from cbpupsis_database.models.curriculum import Course
from cbpupsis_database.models.enrollment import StudentCourseEnrollment, TermEnrollment
from cbpupsis_database.models.evaluations import (
    FacultyEvaluation,
    FacultyEvaluationPeriod,
    FacultyEvaluationTag,
)
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.outbox import OutboxMessage
from cbpupsis_database.models.sections import CourseSection
from cbpupsis_database.models.users import AdminProfile, FacultyProfile, User
from cbpupsis_shared.domains.auth.security import create_challenge_token
from cbpupsis_shared.domains.auth.service.tokens import issue_role_session
from cbpupsis_shared.domains.evaluations import service as evaluations
from cbpupsis_shared.domains.evaluations.constants import QUESTION_IDS
from cbpupsis_shared.domains.evaluations.schemas import EvaluationSubmit
from cbpupsis_shared.domains.iam import service as iam
from cbpupsis_shared.domains.iam.constants import (
    CHAIR_GROUP,
    DEAN_GROUP,
    FACULTY_GROUP,
    FINANCE_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
)
from scripts import seed_iam

STUDENT = "/api/v1/student/evaluations"
FACULTY = "/api/v1/faculty/sections"
ADMIN = "/api/v1/admin/evaluation-results"

POSITION_GROUP = {
    "chairperson": CHAIR_GROUP,
    "dean": DEAN_GROUP,
    "registrar": REGISTRAR_GROUP,
    "finance": FINANCE_GROUP,
}
#: Chair of Computer Science and Dean of CCIS; Registrar and Finance are
#: institution-wide positions with neither.
POSITION_SCOPE = {
    "chairperson": ("Computer Science", None),
    "dean": (None, "CCIS"),
    "registrar": (None, None),
    "finance": (None, None),
}


def ratings(value: int = 4) -> dict[str, int]:
    return dict.fromkeys(QUESTION_IDS, value)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _user(db, email: str, name: str | None = None) -> User:
    user = User(
        email=email,
        password_hash="!evaluation-fixture",
        full_name=name,
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    await db.flush()
    return user


async def _group(db, name: str) -> int:
    return await db.scalar(select(Group.id).where(Group.name == name))


async def _enroll(db, *, student_id, term_id, section_id) -> None:
    # One term enrollment per student and term; a second section reuses it.
    term_enrollment = await db.scalar(
        select(TermEnrollment).where(
            TermEnrollment.student_id == student_id,
            TermEnrollment.academic_term_id == term_id,
        )
    )
    if term_enrollment is None:
        term_enrollment = TermEnrollment(
            student_id=student_id,
            academic_term_id=term_id,
            enrollment_status="enrolled",
        )
        db.add(term_enrollment)
        await db.flush()
    db.add(
        StudentCourseEnrollment(
            term_enrollment_id=term_enrollment.id,
            academic_term_id=term_id,
            section_id=section_id,
            status="enrolled",
        )
    )
    await db.flush()


async def _course(db, code: str, department: str, college: str) -> Course:
    course = Course(
        course_code=code,
        title=f"Synthetic {code}",
        department=department,
        college=college,
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
        is_nstp=False,
    )
    db.add(course)
    await db.flush()
    return course


@pytest.fixture
async def form(db):
    """One open period, three departments, a faculty pair, and six students.

    - ``own``: COMP 301 (Computer Science, CCIS), taught by ``faculty``.
    - ``it``: INTE 301 (Information Technology, CCIS), taught by ``other``.
    - ``acct``: ACCO 301 (Accountancy, CAF), taught by ``other``.
    - ``unenrolled``: another COMP 301 section nobody is enrolled in.
    Every student is enrolled in ``own``; the first is also in ``it``.
    """
    await seed_iam.seed(db)
    now = datetime.now(UTC)
    term = AcademicTerm(
        academic_year="2026-2027",
        semester="First",
        term_type="REGULAR",
        start_date=date(2026, 8, 1),
        end_date=date(2026, 12, 20),
        is_current=True,
        regular_enrollment_start=now - timedelta(days=120),
        regular_enrollment_end=now - timedelta(days=90),
        add_drop_deadline=now - timedelta(days=80),
        grade_submission_deadline=now + timedelta(days=30),
    )
    db.add(term)
    await db.flush()
    period = FacultyEvaluationPeriod(
        academic_term_id=term.id,
        start_date=now - timedelta(days=1),
        end_date=now + timedelta(days=7),
    )
    db.add(period)

    faculty = await _user(db, "evaluated.faculty@example.com", "Faculty Evaluated")
    other = await _user(db, "other.faculty@example.com", "Faculty Other")
    for index, member in enumerate((faculty, other)):
        db.add(
            FacultyProfile(
                user_id=member.id, employee_id=f"EVAL-F-{index}", department="CS"
            )
        )
        await iam.add_user_to_group(db, member.id, await _group(db, FACULTY_GROUP))

    comp = await _course(db, "COMP 301", "Computer Science", "CCIS")
    inte = await _course(db, "INTE 301", "Information Technology", "CCIS")
    acco = await _course(db, "ACCO 301", "Accountancy", "CAF")
    own = CourseSection(
        academic_term_id=term.id,
        course_id=comp.id,
        faculty_id=faculty.id,
        section_name="BSCS 3-1",
        capacity=50,
    )
    unenrolled = CourseSection(
        academic_term_id=term.id,
        course_id=comp.id,
        faculty_id=faculty.id,
        section_name="BSCS 3-2",
        capacity=50,
    )
    it = CourseSection(
        academic_term_id=term.id,
        course_id=inte.id,
        faculty_id=other.id,
        section_name="BSIT 3-1",
        capacity=50,
    )
    acct = CourseSection(
        academic_term_id=term.id,
        course_id=acco.id,
        faculty_id=other.id,
        section_name="BSA 3-1",
        capacity=50,
    )
    db.add_all([own, unenrolled, it, acct])
    await db.flush()

    students = []
    student_group = await _group(db, STUDENT_GROUP)
    for index in range(6):
        student = await _user(db, f"evaluating.student{index}@example.com")
        await iam.add_user_to_group(db, student.id, student_group)
        await _enroll(db, student_id=student.id, term_id=term.id, section_id=own.id)
        students.append(student)
    await _enroll(db, student_id=students[0].id, term_id=term.id, section_id=it.id)

    admins = {}
    for position, (department, college) in POSITION_SCOPE.items():
        admin = await _user(db, f"evaluation-{position}@example.com")
        db.add(
            AdminProfile(
                user_id=admin.id,
                position=position,
                department=department,
                college=college,
                is_active=True,
            )
        )
        group_id = await _group(db, POSITION_GROUP[position])
        await iam.add_user_to_group(db, admin.id, group_id)
        await iam.stage_admin_position_policies(db, [(admin.id, position)])
        admins[position] = admin
    await db.commit()

    return {
        "term": term,
        "period": period,
        "faculty": faculty,
        "other": other,
        "own": own,
        "unenrolled": unenrolled,
        "it": it,
        "acct": acct,
        "students": students,
        "admins": admins,
    }


async def student_headers(db, student) -> dict[str, str]:
    pair = await issue_role_session(
        db, student.id, role="student", ip_address="192.0.2.10"
    )
    return bearer(pair.access_token)


async def faculty_headers(db, faculty) -> dict[str, str]:
    pair = await issue_role_session(
        db, faculty.id, role="faculty", ip_address="192.0.2.10", mfa=True
    )
    return bearer(pair.access_token)


async def admin_headers(db, form, position) -> dict[str, str]:
    department, college = POSITION_SCOPE[position]
    pair = await issue_role_session(
        db,
        form["admins"][position].id,
        role="admin",
        ip_address="192.0.2.10",
        mfa=True,
        claims={
            "position": position,
            "department_id": department,
            "college_id": college,
        },
    )
    return bearer(pair.access_token)


async def submit_all(db, form, count: int, section_key: str = "own") -> None:
    """Store ``count`` evaluations through the real service path."""
    for index, student in enumerate(form["students"][:count]):
        await evaluations.submit_evaluation(
            db,
            student_id=student.id,
            data=EvaluationSubmit(
                section_id=form[section_key].id,
                ratings=ratings(1 + index % 5),
                comment=f"Synthetic comment {index}",
            ),
        )


# --- Student: list and submit -------------------------------------------------


async def test_ac_form_001_1_lists_enrolled_sections_with_instructor_and_flag(
    client, db, form
):
    student = form["students"][0]
    await submit_all(db, form, 1, section_key="it")
    response = await client.get(STUDENT, headers=await student_headers(db, student))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["period"]["isOpen"] is True
    assert body["period"]["academicTermId"] == str(form["term"].id)
    assert {"opensAt", "closesAt", "id"} <= set(body["period"])
    assert [question["id"] for question in body["questions"]] == list(QUESTION_IDS)
    assert body["scale"] == {"min": 1, "max": 5}
    sections = {item["sectionId"]: item for item in body["sections"]}
    # Only enrolled sections; the unenrolled and Accountancy ones are absent.
    assert set(sections) == {str(form["own"].id), str(form["it"].id)}
    own = sections[str(form["own"].id)]
    assert own["instructorName"] == "Faculty Evaluated"
    assert own["courseCode"] == "COMP 301"
    assert own["sectionName"] == "BSCS 3-1"
    assert own["evaluated"] is False
    assert sections[str(form["it"].id)]["evaluated"] is True
    assert response.headers["cache-control"] == "private, no-store"


async def test_ac_form_001_2_submit_accepts_and_marks_section_evaluated(
    client, db, form
):
    headers = await student_headers(db, form["students"][1])
    response = await client.post(
        STUDENT,
        headers=headers,
        json={
            "sectionId": str(form["own"].id),
            "ratings": ratings(5),
            "comment": "  Clear lectures.  ",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json() == {"sectionId": str(form["own"].id), "evaluated": True}
    listed = await client.get(STUDENT, headers=headers)
    own = next(
        item
        for item in listed.json()["sections"]
        if item["sectionId"] == str(form["own"].id)
    )
    assert own["evaluated"] is True
    stored = (await db.scalars(select(FacultyEvaluation))).one()
    assert stored.comments == "Clear lectures."


async def test_ac_form_001_2_comment_is_optional(client, db, form):
    response = await client.post(
        STUDENT,
        headers=await student_headers(db, form["students"][2]),
        json={"sectionId": str(form["own"].id), "ratings": ratings(3)},
    )
    assert response.status_code == 201, response.text
    assert (await db.scalars(select(FacultyEvaluation))).one().comments is None


@pytest.mark.parametrize(
    "bad_ratings",
    [
        {QUESTION_IDS[0]: 5},
        {**ratings(), "extra_question": 3},
        {**ratings(), QUESTION_IDS[0]: 6},
        {**ratings(), QUESTION_IDS[0]: 0},
        {**ratings(), QUESTION_IDS[0]: "5"},
    ],
)
async def test_ac_form_001_2_ratings_must_cover_every_question_in_range(
    client, db, form, bad_ratings
):
    response = await client.post(
        STUDENT,
        headers=await student_headers(db, form["students"][0]),
        json={"sectionId": str(form["own"].id), "ratings": bad_ratings},
    )
    assert response.status_code == 422, response.text
    assert (await db.scalars(select(FacultyEvaluation))).all() == []
    assert (await db.scalars(select(FacultyEvaluationTag))).all() == []


async def test_ac_form_001_3_no_row_links_student_to_rating_or_comment(
    client, db, form
):
    student = form["students"][0]
    comment = "A distinctive synthetic comment"
    response = await client.post(
        STUDENT,
        headers=await student_headers(db, student),
        json={
            "sectionId": str(form["own"].id),
            "ratings": ratings(2),
            "comment": comment,
        },
    )
    assert response.status_code == 201, response.text

    # The answers row carries only the section, ratings, comment, and the day.
    answers = FacultyEvaluation.__table__
    assert set(answers.columns.keys()) == {
        "id",
        "section_id",
        "ratings",
        "comments",
        "submitted_on",
    }
    row = (await db.execute(select(answers))).mappings().one()
    assert row["section_id"] == form["own"].id
    assert row["ratings"] == ratings(2)
    assert row["comments"] == comment
    assert type(row["submitted_on"]) is date
    assert row["submitted_on"] == datetime.now(UTC).date()

    # The evaluated mark is a separate table that holds no answers or time.
    tags = FacultyEvaluationTag.__table__
    assert set(tags.columns.keys()) == {
        "id",
        "student_id",
        "section_id",
        "evaluation_period_id",
        "has_submitted",
    }
    tag = (await db.execute(select(tags))).mappings().one()
    assert tag["student_id"] == student.id

    # Inspect every row of every table: none holds both the student's id and a
    # rating or the comment.
    student_values = {student.id, str(student.id), student.id.hex}
    for table in Base.metadata.sorted_tables:
        for found in (await db.execute(select(table))).mappings().all():
            values = list(found.values())
            if not any(
                isinstance(value, uuid.UUID | str) and value in student_values
                for value in values
            ):
                continue
            assert "ratings" not in found, table.name
            assert "comments" not in found, table.name
            for value in values:
                assert value != ratings(2), table.name
                assert not (isinstance(value, str) and comment in value), table.name


async def test_ac_form_001_4_second_submission_is_refused(client, db, form):
    headers = await student_headers(db, form["students"][0])
    body = {"sectionId": str(form["own"].id), "ratings": ratings()}
    first = await client.post(STUDENT, headers=headers, json=body)
    assert first.status_code == 201, first.text
    second = await client.post(STUDENT, headers=headers, json=body)
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "EVALUATION_ALREADY_SUBMITTED"
    assert len((await db.scalars(select(FacultyEvaluation))).all()) == 1
    assert len((await db.scalars(select(FacultyEvaluationTag))).all()) == 1


async def test_ac_form_001_6_submission_outside_the_period_is_refused(
    client, db, form, monkeypatch
):
    headers = await student_headers(db, form["students"][0])
    period = form["period"]
    monkeypatch.setattr(
        evaluations, "_now", lambda: datetime.now(UTC) + timedelta(days=30)
    )
    response = await client.post(
        STUDENT,
        headers=headers,
        json={"sectionId": str(form["own"].id), "ratings": ratings()},
    )
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "EVALUATION_PERIOD_CLOSED"
    assert datetime.fromisoformat(body["opensAt"]) == period.start_date
    assert datetime.fromisoformat(body["closesAt"]) == period.end_date
    assert (await db.scalars(select(FacultyEvaluation))).all() == []
    assert (await db.scalars(select(FacultyEvaluationTag))).all() == []


async def test_ac_form_001_6_term_without_a_period_is_closed_with_null_dates(
    client, db, form
):
    await db.delete(form["period"])
    await db.commit()
    response = await client.post(
        STUDENT,
        headers=await student_headers(db, form["students"][0]),
        json={"sectionId": str(form["own"].id), "ratings": ratings()},
    )
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "EVALUATION_PERIOD_CLOSED"
    assert body["opensAt"] is None and body["closesAt"] is None


@pytest.mark.parametrize("section_key", ["unenrolled", "acct", None])
async def test_ac_form_001_7_section_not_enrolled_is_not_found(
    client, db, form, section_key
):
    section_id = form[section_key].id if section_key else uuid.uuid4()
    response = await client.post(
        STUDENT,
        headers=await student_headers(db, form["students"][0]),
        json={"sectionId": str(section_id), "ratings": ratings()},
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"
    assert (await db.scalars(select(FacultyEvaluationTag))).all() == []


# --- Results ------------------------------------------------------------------


async def test_ac_form_001_5_faculty_reads_own_results_without_student_ids(
    client, db, form
):
    await submit_all(db, form, 5)
    response = await client.get(
        f"{FACULTY}/{form['own'].id}/evaluation-results",
        headers=await faculty_headers(db, form["faculty"]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sectionId"] == str(form["own"].id)
    assert body["responseCount"] == 5
    assert body["minimumResponses"] == 5
    assert body["insufficientResponses"] is False
    assert [item["questionId"] for item in body["questions"]] == list(QUESTION_IDS)
    for question in body["questions"]:
        # Ratings 1, 2, 3, 4, 5 were each given once.
        assert question["counts"] == {"1": 1, "2": 1, "3": 1, "4": 1, "5": 1}
        assert question["average"] == 3.0
    assert sorted(body["comments"]) == [f"Synthetic comment {i}" for i in range(5)]
    for student in form["students"]:
        assert str(student.id) not in response.text
        assert student.id.hex not in response.text
    assert "studentId" not in response.text
    assert response.headers["cache-control"] == "private, no-store"


async def test_ac_form_001_5_faculty_reading_another_faculty_section_is_not_found(
    client, db, form
):
    await submit_all(db, form, 5)
    response = await client.get(
        f"{FACULTY}/{form['own'].id}/evaluation-results",
        headers=await faculty_headers(db, form["other"]),
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_form_001_8_too_few_responses_hide_faculty_results(client, db, form):
    await submit_all(db, form, 4)
    response = await client.get(
        f"{FACULTY}/{form['own'].id}/evaluation-results",
        headers=await faculty_headers(db, form["faculty"]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["insufficientResponses"] is True
    assert body["responseCount"] == 4
    assert body["questions"] == [] and body["comments"] == []
    assert "Synthetic comment" not in response.text


async def test_ac_form_001_8_too_few_responses_hide_admin_results(client, db, form):
    await submit_all(db, form, 4)
    response = await client.get(
        ADMIN,
        params={"sectionId": str(form["own"].id)},
        headers=await admin_headers(db, form, "chairperson"),
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["insufficientResponses"] is True
    assert item["questions"] == [] and item["comments"] == []
    assert "Synthetic comment" not in response.text


async def test_ac_form_001_8_minimum_follows_the_setting(client, db, form, monkeypatch):
    from cbpupsis_core.config import settings

    monkeypatch.setattr(settings, "evaluation_min_responses", 2)
    await submit_all(db, form, 2)
    response = await client.get(
        f"{FACULTY}/{form['own'].id}/evaluation-results",
        headers=await faculty_headers(db, form["faculty"]),
    )
    assert response.status_code == 200, response.text
    assert response.json()["insufficientResponses"] is False
    assert response.json()["minimumResponses"] == 2


@pytest.mark.parametrize(
    ("position", "status", "visible"),
    [
        ("chairperson", 200, {"own", "unenrolled"}),
        ("dean", 200, {"own", "unenrolled", "it"}),
        ("registrar", 403, None),
        ("finance", 403, None),
    ],
)
async def test_ac_form_001_5_admin_results_scope_per_role(
    client, db, form, position, status, visible
):
    await submit_all(db, form, 5)
    response = await client.get(ADMIN, headers=await admin_headers(db, form, position))
    assert response.status_code == status, response.text
    if status == 403:
        assert response.json()["code"] == "AUTH_INSUFFICIENT_ROLE"
        return
    body = response.json()
    assert {item["sectionId"] for item in body["items"]} == {
        str(form[key].id) for key in visible
    }
    assert body["total"] == len(visible)
    own = next(i for i in body["items"] if i["sectionId"] == str(form["own"].id))
    assert own["insufficientResponses"] is False
    assert own["instructorName"] == "Faculty Evaluated"
    for student in form["students"]:
        assert str(student.id) not in response.text


@pytest.mark.parametrize(
    ("position", "foreign_key"),
    [("chairperson", "it"), ("chairperson", "acct"), ("dean", "acct")],
)
async def test_ac_form_001_5_admin_section_outside_scope_is_not_found(
    client, db, form, position, foreign_key
):
    response = await client.get(
        ADMIN,
        params={"sectionId": str(form[foreign_key].id)},
        headers=await admin_headers(db, form, position),
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_form_001_5_admin_reads_one_in_scope_section(client, db, form):
    await submit_all(db, form, 5)
    response = await client.get(
        ADMIN,
        params={"sectionId": str(form["own"].id)},
        headers=await admin_headers(db, form, "dean"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["responseCount"] == 5
    assert len(body["items"][0]["comments"]) == 5


# --- Session contracts on every endpoint ---------------------------------------


def _endpoints(form):
    return [
        ("student", "GET", STUDENT, {}),
        (
            "student",
            "POST",
            STUDENT,
            {"json": {"sectionId": str(form["own"].id), "ratings": ratings()}},
        ),
        ("faculty", "GET", f"{FACULTY}/{form['own'].id}/evaluation-results", {}),
        ("admin", "GET", ADMIN, {}),
    ]


def _subject(form, role):
    return {
        "student": form["students"][0],
        "faculty": form["faculty"],
        "admin": form["admins"]["chairperson"],
    }[role]


async def test_ac_form_001_session_expired_on_every_endpoint(client, db, form):
    headers = {
        "student": await student_headers(db, form["students"][0]),
        "faculty": await faculty_headers(db, form["faculty"]),
        "admin": await admin_headers(db, form, "chairperson"),
    }
    for session in (await db.scalars(select(UserActiveSession))).all():
        session.last_activity_at = datetime.now(UTC) - timedelta(days=2)
    await db.commit()
    for role, method, path, payload in _endpoints(form):
        response = await client.request(method, path, headers=headers[role], **payload)
        assert response.status_code == 401, (path, response.text)
        assert response.json()["code"] == "AUTH_SESSION_EXPIRED", path


async def test_ac_form_001_mfa_required_on_every_endpoint(client, db, form):
    for role, method, path, payload in _endpoints(form):
        token, _, _ = create_challenge_token(
            _subject(form, role).id, role=role, enrollment_required=False
        )
        response = await client.request(method, path, headers=bearer(token), **payload)
        assert response.status_code == 401, (path, response.text)
        assert response.json()["code"] == "AUTH_MFA_REQUIRED", path


# --- Email template 11: the period-open notice --------------------------------


async def test_open_period_notifies_students_with_pending_evaluations_once(
    db, form, drain_outbox, sent_emails
):
    """Students with a class left to evaluate hear once per period."""
    await submit_all(db, form, 1, section_key="it")
    for index in range(1, 6):
        await evaluations.submit_evaluation(
            db,
            student_id=form["students"][index].id,
            data=EvaluationSubmit(section_id=form["own"].id, ratings=ratings(4)),
        )

    # Student 0 still has "own"; students 1 to 5 are done.
    assert await evaluations.notify_open_periods(db) == 1
    assert await evaluations.notify_open_periods(db) == 0

    [event] = list(
        await db.scalars(
            select(OutboxMessage).where(
                OutboxMessage.event_name == "evaluations.period_open"
            )
        )
    )
    assert event.payload["user_id"] == str(form["students"][0].id)
    assert event.payload["pending_count"] == 1

    await drain_outbox()
    [mail] = [m for m in sent_emails if "Faculty Evaluations" in m["subject"]]
    assert mail["subject"] == "[CBPUPSIS] Action Required: Complete Faculty Evaluations"
    assert mail["to"] == "evaluating.student0@example.com"
    assert "1 classes" in mail["body"]
    assert "/evaluations" in mail["body"]
    assert "cryptographic" not in mail["body"].lower()


async def test_closed_period_sends_no_notice(db, form):
    later = datetime.now(UTC) + timedelta(days=30)
    assert await evaluations.notify_open_periods(db, as_of=later) == 0
