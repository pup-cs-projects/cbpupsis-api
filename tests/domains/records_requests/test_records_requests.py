"""Acceptance tests for US-FORM-005 (AC-FORM-005.1 to AC-FORM-005.7)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from httpx import AsyncClient
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_auth import service as admin_service
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.billing import StudentBillingAccount, StudentHold
from cbpupsis_database.models.curriculum import (
    Course,
    Curriculum,
    CurriculumCourse,
    Program,
)
from cbpupsis_database.models.sections import CourseSection, SectionSchedule
from cbpupsis_database.models.users import (
    AdminPosition,
    StudentProfile,
    User,
    UserProfile,
)
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.auth.exceptions import InsufficientRoleError
from cbpupsis_shared.domains.auth.security import totp_at
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.records_requests import service as records_service
from cbpupsis_shared.domains.users import service as users_service
from cbpupsis_shared.domains.users.constants import POSITION_GROUPS
from scripts import seed_iam

STUDENT_URL = "/api/v1/student/records-requests"
ADMIN_URL = "/api/v1/admin/records-requests"
PUBLIC_VERIFY_URL = "/api/v1/public/records/verify"
ENROLLMENT_SUBMIT_URL = "/api/v1/student/enrollment/submit"
PASSWORD = "Strong-Password-123!"


class _SessionWrapper:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> AsyncSession:
        return self._session

    async def __aexit__(self, *exc: object) -> None:
        return None


@pytest.fixture(autouse=True)
async def _seed_iam(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scripts.seed_iam.AsyncSessionLocal", lambda: _SessionWrapper(db)
    )
    await seed_iam.seed()


async def _create_program(
    db: AsyncSession,
    *,
    code: str,
    department: str,
    college: str,
) -> tuple[Program, Curriculum]:
    program = Program(
        code=code,
        name=f"Bachelor of Science in {department}",
        department=department,
        college=college,
        total_units_required=Decimal("150.0"),
        is_active=True,
    )
    db.add(program)
    await db.flush()
    curriculum = Curriculum(
        program_id=program.id,
        curriculum_year="2026",
        is_active=True,
    )
    db.add(curriculum)
    await db.flush()
    return program, curriculum


async def _create_and_login_student(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    student_number: str,
    full_name: str,
    program: Program,
    curriculum: Curriculum,
) -> tuple[User, dict[str, str]]:
    user = await auth_service.create_console_account(
        db, email=email, password=PASSWORD, full_name=full_name
    )
    await users_service.mark_email_verified(db, user.id)
    user.password_change_required = False
    parts = full_name.split(" ", 1)
    db.add(
        UserProfile(
            user_id=user.id,
            first_name=parts[0],
            last_name=parts[1] if len(parts) > 1 else parts[0],
            birthdate=date(2004, 1, 15),
            profile_completed=True,
        )
    )
    db.add(
        StudentProfile(
            user_id=user.id,
            student_number=student_number,
            program_id=program.id,
            curriculum_id=curriculum.id,
            year_level=3,
        )
    )
    group_id = await iam_service.get_group_id_by_name(db, "Students")
    assert group_id is not None
    await iam_service.add_user_to_group(db, user.id, group_id)
    await db.commit()

    resp = await client.post(
        "/api/v1/auth/student/login",
        json={
            "student_number": student_number,
            "birthdate": "2004-01-15",
            "password": PASSWORD,
        },
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


async def _create_and_login_admin(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    position: AdminPosition,
    department: str | None = None,
    college: str | None = None,
) -> tuple[User, dict[str, str]]:
    user = await auth_service.create_console_account(
        db,
        email=email,
        password=PASSWORD,
        full_name=f"Admin {position.value.title()}",
    )
    await users_service.mark_email_verified(db, user.id)
    group_id = await iam_service.get_group_id_by_name(db, POSITION_GROUPS[position])
    assert group_id is not None
    await iam_service.add_user_to_group(db, user.id, group_id)
    await admin_service.configure_admin_profile(
        db,
        user_id=user.id,
        position=position,
        department_id=department,
        college_id=college,
    )
    await db.commit()

    resp = await client.post(
        "/api/v1/auth/admin/login",
        json={"email": email, "password": PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    challenge = resp.json()["challenge_token"]
    enroll = await client.post(
        "/api/v1/auth/admin/mfa/totp/enroll",
        json={"challenge_token": challenge},
    )
    assert enroll.status_code == 200, enroll.text
    secret = enroll.json()["secret"]
    code = totp_at(secret, int(datetime.now(UTC).timestamp()) // 30)
    confirm = await client.post(
        "/api/v1/auth/admin/mfa/totp/confirm",
        json={"challenge_token": challenge, "code": code},
    )
    assert confirm.status_code == 200, confirm.text
    token = confirm.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("request_type", ["TRANSCRIPT", "HONORABLE_DISMISSAL"])
async def test_ac_form_005_1_student_files_request_pending_clearance(
    client: AsyncClient,
    db: AsyncSession,
    request_type: str,
) -> None:
    """Filing a transcript or dismissal request saves as PENDING_CLEARANCE."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    _, headers = await _create_and_login_student(
        client,
        db,
        email=f"student-{request_type.lower()}@example.com",
        student_number=f"2024-00001-{request_type[:2]}-0",
        full_name="Juan Dela Cruz",
        program=program,
        curriculum=curriculum,
    )

    resp = await client.post(
        STUDENT_URL,
        json={"type": request_type, "purpose": "Transfer application"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["type"] == request_type
    assert body["purpose"] == "Transfer application"
    assert body["state"] == "PENDING_CLEARANCE"
    assert body["verificationCode"] is None

    get_resp = await client.get(f"{STUDENT_URL}/{body['requestId']}", headers=headers)
    assert get_resp.status_code == 200, get_resp.text
    assert get_resp.json()["requestId"] == body["requestId"]
    assert get_resp.json()["state"] == "PENDING_CLEARANCE"

    list_resp = await client.get(STUDENT_URL, headers=headers)
    assert list_resp.status_code == 200, list_resp.text
    assert [item["requestId"] for item in list_resp.json()] == [body["requestId"]]


async def test_ac_form_005_2_issue_blocked_by_open_holds(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """Issuing with open holds returns 409 RECORDS_CLEARANCE_INCOMPLETE."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    student, student_headers = await _create_and_login_student(
        client,
        db,
        email="held-student@example.com",
        student_number="2024-00002-MN-0",
        full_name="Maria Clara",
        program=program,
        curriculum=curriculum,
    )
    _, registrar_headers = await _create_and_login_admin(
        client,
        db,
        email="registrar-holds@example.com",
        position=AdminPosition.registrar,
    )

    now = datetime.now(UTC)
    term = AcademicTerm(
        academic_year="2026-2027",
        semester="First Semester",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 1, 1),
        is_current=True,
        regular_enrollment_start=now - timedelta(days=1),
        regular_enrollment_end=now + timedelta(days=7),
        add_drop_deadline=now + timedelta(days=14),
        grade_submission_deadline=now + timedelta(days=30),
    )
    db.add(term)
    await db.flush()
    db.add(
        StudentBillingAccount(
            student_id=student.id,
            academic_term_id=term.id,
            gross_amount=Decimal("1500.00"),
            fhe_subsidy_amount=Decimal("0.00"),
            amount_paid=Decimal("0.00"),
            payment_status="unpaid",
            due_date=date(2026, 9, 15),
        )
    )
    db.add(
        StudentHold(
            student_id=student.id,
            hold_type="DISCIPLINARY",
            office="Office of Student Conduct",
            description="Pending disciplinary clearance",
            blocks_enrollment=True,
        )
    )
    await db.commit()

    filed = await client.post(
        STUDENT_URL,
        json={"type": "TRANSCRIPT", "purpose": "Employment"},
        headers=student_headers,
    )
    assert filed.status_code == 201, filed.text
    request_id = filed.json()["requestId"]

    decision = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "ISSUE"},
        headers=registrar_headers,
    )
    assert decision.status_code == 409, decision.text
    err = decision.json()
    assert err["code"] == "RECORDS_CLEARANCE_INCOMPLETE"
    hold_types = {h["type"] for h in err["details"]["holds"]}
    assert {"FINANCIAL", "DISCIPLINARY"} <= hold_types

    # Request remains PENDING_CLEARANCE and no audit entry was written.
    after = await client.get(f"{STUDENT_URL}/{request_id}", headers=student_headers)
    assert after.json()["state"] == "PENDING_CLEARANCE"
    audits = (await db.scalars(select(AuditEntry))).all()
    assert [a for a in audits if a.target_id == request_id] == []


@pytest.mark.parametrize("request_type", ["TRANSCRIPT", "HONORABLE_DISMISSAL"])
async def test_ac_form_005_3_issue_without_holds_stores_pdf_code_and_audit(
    client: AsyncClient,
    db: AsyncSession,
    request_type: str,
) -> None:
    """Issuing without holds stores PDF, sets code, audits, and restricts download."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    owner, owner_headers = await _create_and_login_student(
        client,
        db,
        email=f"owner-{request_type.lower()}@example.com",
        student_number=f"2024-00003-{request_type[:2]}-0",
        full_name="Jose Rizal",
        program=program,
        curriculum=curriculum,
    )
    _, other_headers = await _create_and_login_student(
        client,
        db,
        email=f"other-{request_type.lower()}@example.com",
        student_number=f"2024-00004-{request_type[:2]}-0",
        full_name="Andres Bonifacio",
        program=program,
        curriculum=curriculum,
    )
    registrar, registrar_headers = await _create_and_login_admin(
        client,
        db,
        email=f"registrar-{request_type.lower()}@example.com",
        position=AdminPosition.registrar,
    )

    filed = await client.post(
        STUDENT_URL,
        json={"type": request_type, "purpose": "Graduate school"},
        headers=owner_headers,
    )
    assert filed.status_code == 201, filed.text
    request_id = filed.json()["requestId"]

    # Document download before issue is refused.
    pre_doc = await client.get(
        f"{STUDENT_URL}/{request_id}/document", headers=owner_headers
    )
    assert pre_doc.status_code == 409

    issued = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "ISSUE"},
        headers=registrar_headers,
    )
    assert issued.status_code == 200, issued.text
    payload = issued.json()
    assert payload["state"] == "ISSUED"
    assert payload["verificationCode"]
    assert payload["issuedAt"] is not None

    # Owner downloads valid PDF.
    doc_resp = await client.get(
        f"{STUDENT_URL}/{request_id}/document", headers=owner_headers
    )
    assert doc_resp.status_code == 200, doc_resp.text
    assert doc_resp.headers["content-type"] == "application/pdf"
    assert doc_resp.content.startswith(b"%PDF-")
    reader = PdfReader(BytesIO(doc_resp.content))
    assert len(reader.pages) >= 1

    # Another student and an admin receive 404 RESOURCE_NOT_FOUND.
    other_doc = await client.get(
        f"{STUDENT_URL}/{request_id}/document", headers=other_headers
    )
    assert other_doc.status_code == 404
    assert other_doc.json()["code"] == "RESOURCE_NOT_FOUND"

    admin_doc = await client.get(
        f"{STUDENT_URL}/{request_id}/document", headers=registrar_headers
    )
    assert admin_doc.status_code == 404
    assert admin_doc.json()["code"] == "RESOURCE_NOT_FOUND"

    # Exactly one audit row written for the issue.
    audits = (
        await db.scalars(
            select(AuditEntry).where(
                AuditEntry.target_type == "records_request",
                AuditEntry.target_id == request_id,
            )
        )
    ).all()
    assert len(audits) == 1
    assert audits[0].action == "records_request.issued"
    assert audits[0].actor_id == registrar.id
    assert audits[0].new_state == {"state": "ISSUED"}
    assert owner.id is not None


async def test_ac_form_005_4_enrollment_refused_after_honorable_dismissal(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """After honorable dismissal is issued, enrollment submit returns 409."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    _, student_headers = await _create_and_login_student(
        client,
        db,
        email="dismissed-student@example.com",
        student_number="2024-00005-MN-0",
        full_name="Apolinario Mabini",
        program=program,
        curriculum=curriculum,
    )
    _, registrar_headers = await _create_and_login_admin(
        client,
        db,
        email="registrar-dismiss@example.com",
        position=AdminPosition.registrar,
    )

    now = datetime.now(UTC)
    term = AcademicTerm(
        academic_year="2026-2027",
        semester="First Semester",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 1, 1),
        is_current=True,
        regular_enrollment_start=now - timedelta(days=1),
        regular_enrollment_end=now + timedelta(days=7),
        add_drop_deadline=now + timedelta(days=14),
        grade_submission_deadline=now + timedelta(days=30),
    )
    db.add(term)
    await db.flush()
    course = Course(
        course_code="CS101",
        title="Intro to Computing",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
        is_active=True,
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
        course_id=course.id,
        academic_term_id=term.id,
        section_name="BSCS 1-1",
        capacity=40,
        status="open",
    )
    db.add(section)
    await db.flush()
    db.add(
        SectionSchedule(
            section_id=section.id,
            day_of_week=1,
            start_time=time(8, 0),
            end_time=time(11, 0),
            room="S501",
            schedule_type="lecture",
        )
    )
    await db.commit()

    filed = await client.post(
        STUDENT_URL,
        json={"type": "HONORABLE_DISMISSAL", "purpose": "Transferring out"},
        headers=student_headers,
    )
    assert filed.status_code == 201, filed.text
    request_id = filed.json()["requestId"]

    issued = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "ISSUE"},
        headers=registrar_headers,
    )
    assert issued.status_code == 200, issued.text

    enroll = await client.post(
        ENROLLMENT_SUBMIT_URL,
        json={
            "academicTermId": str(term.id),
            "sectionIds": [str(section.id)],
            "confirmation": True,
        },
        headers=student_headers,
    )
    assert enroll.status_code == 409, enroll.text
    assert enroll.json()["code"] == "ENROLL_TRANSFERRED_OUT"


async def test_ac_form_005_5_reject_remarks_audit_and_already_decided(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """Reject requires remarks (422), writes 1 audit, and blocks re-decision (409)."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    _, student_headers = await _create_and_login_student(
        client,
        db,
        email="rejected-student@example.com",
        student_number="2024-00006-MN-0",
        full_name="Emilio Aguinaldo",
        program=program,
        curriculum=curriculum,
    )
    registrar, registrar_headers = await _create_and_login_admin(
        client,
        db,
        email="registrar-reject@example.com",
        position=AdminPosition.registrar,
    )

    filed = await client.post(
        STUDENT_URL,
        json={"type": "TRANSCRIPT", "purpose": "Scholarship"},
        headers=student_headers,
    )
    assert filed.status_code == 201, filed.text
    request_id = filed.json()["requestId"]

    for bad_body in ({"decision": "REJECT"}, {"decision": "REJECT", "remarks": "   "}):
        bad = await client.patch(
            f"{ADMIN_URL}/{request_id}",
            json=bad_body,
            headers=registrar_headers,
        )
        assert bad.status_code == 422, bad.text
        assert bad.json()["code"] == "DECISION_REMARKS_REQUIRED"

    rejected = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "REJECT", "remarks": "Incomplete clearance form"},
        headers=registrar_headers,
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "REJECTED"
    assert rejected.json()["remarks"] == "Incomplete clearance form"

    # Re-deciding returns 409 REQUEST_ALREADY_DECIDED.
    again = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "ISSUE"},
        headers=registrar_headers,
    )
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "REQUEST_ALREADY_DECIDED"

    audits = (
        await db.scalars(
            select(AuditEntry).where(
                AuditEntry.target_type == "records_request",
                AuditEntry.target_id == request_id,
            )
        )
    ).all()
    assert len(audits) == 1
    assert audits[0].action == "records_request.rejected"
    assert audits[0].actor_id == registrar.id


async def test_ac_form_005_6_public_verify_minimal_fields_and_404(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """Public verify needs no session and returns type, studentName, issuedAt."""
    program, curriculum = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    _, student_headers = await _create_and_login_student(
        client,
        db,
        email="verify-student@example.com",
        student_number="2024-00007-MN-0",
        full_name="Gabriela Silang",
        program=program,
        curriculum=curriculum,
    )
    _, registrar_headers = await _create_and_login_admin(
        client,
        db,
        email="registrar-verify@example.com",
        position=AdminPosition.registrar,
    )

    filed = await client.post(
        STUDENT_URL,
        json={"type": "TRANSCRIPT", "purpose": "Board exam"},
        headers=student_headers,
    )
    request_id = filed.json()["requestId"]
    issued = await client.patch(
        f"{ADMIN_URL}/{request_id}",
        json={"decision": "ISSUE"},
        headers=registrar_headers,
    )
    code = issued.json()["verificationCode"]

    verify_ok = await client.get(f"{PUBLIC_VERIFY_URL}/{code}")
    assert verify_ok.status_code == 200, verify_ok.text
    data = verify_ok.json()
    assert set(data) == {"type", "studentName", "issuedAt"}
    assert data["type"] == "TRANSCRIPT"
    assert data["studentName"] == "Gabriela Silang"

    verify_missing = await client.get(f"{PUBLIC_VERIFY_URL}/unknown-code-1234567890")
    assert verify_missing.status_code == 404
    assert verify_missing.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_form_005_7_admin_role_scope_and_permissions(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """Registrar sees all and decides; Dean/Chair see scope; Finance gets 403."""
    cs_prog, cs_curr = await _create_program(
        db, code="BSCS", department="Computer Science", college="CCIS"
    )
    it_prog, it_curr = await _create_program(
        db, code="BSIT", department="Information Technology", college="CCIS"
    )
    ce_prog, ce_curr = await _create_program(
        db, code="BSCE", department="Civil Engineering", college="CE"
    )

    _, cs_headers = await _create_and_login_student(
        client,
        db,
        email="scope-cs@example.com",
        student_number="2024-00101-MN-0",
        full_name="Student CS",
        program=cs_prog,
        curriculum=cs_curr,
    )
    _, it_headers = await _create_and_login_student(
        client,
        db,
        email="scope-it@example.com",
        student_number="2024-00102-MN-0",
        full_name="Student IT",
        program=it_prog,
        curriculum=it_curr,
    )
    _, ce_headers = await _create_and_login_student(
        client,
        db,
        email="scope-ce@example.com",
        student_number="2024-00103-MN-0",
        full_name="Student CE",
        program=ce_prog,
        curriculum=ce_curr,
    )

    cs_req = (
        await client.post(
            STUDENT_URL,
            json={"type": "TRANSCRIPT", "purpose": "CS"},
            headers=cs_headers,
        )
    ).json()["requestId"]
    it_req = (
        await client.post(
            STUDENT_URL,
            json={"type": "TRANSCRIPT", "purpose": "IT"},
            headers=it_headers,
        )
    ).json()["requestId"]
    ce_req = (
        await client.post(
            STUDENT_URL,
            json={"type": "HONORABLE_DISMISSAL", "purpose": "CE"},
            headers=ce_headers,
        )
    ).json()["requestId"]

    _, registrar_headers = await _create_and_login_admin(
        client, db, email="scope-reg@example.com", position=AdminPosition.registrar
    )
    _, dean_headers = await _create_and_login_admin(
        client,
        db,
        email="scope-dean@example.com",
        position=AdminPosition.dean,
        college="CCIS",
    )
    _, chair_headers = await _create_and_login_admin(
        client,
        db,
        email="scope-chair@example.com",
        position=AdminPosition.chairperson,
        department="Computer Science",
    )
    _, finance_headers = await _create_and_login_admin(
        client, db, email="scope-fin@example.com", position=AdminPosition.finance
    )

    # Registrar sees all and can decide.
    reg_list = await client.get(ADMIN_URL, headers=registrar_headers)
    assert reg_list.status_code == 200
    assert {item["requestId"] for item in reg_list.json()} == {cs_req, it_req, ce_req}

    # Dean sees only own college (CCIS: cs_req and it_req) and gets 403 on PATCH.
    dean_list = await client.get(ADMIN_URL, headers=dean_headers)
    assert dean_list.status_code == 200
    assert {item["requestId"] for item in dean_list.json()} == {cs_req, it_req}
    dean_patch = await client.patch(
        f"{ADMIN_URL}/{cs_req}", json={"decision": "ISSUE"}, headers=dean_headers
    )
    assert dean_patch.status_code == 403
    assert dean_patch.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Chair sees only own department (Computer Science: cs_req) and gets 403 on PATCH.
    chair_list = await client.get(ADMIN_URL, headers=chair_headers)
    assert chair_list.status_code == 200
    assert {item["requestId"] for item in chair_list.json()} == {cs_req}
    chair_patch = await client.patch(
        f"{ADMIN_URL}/{cs_req}", json={"decision": "ISSUE"}, headers=chair_headers
    )
    assert chair_patch.status_code == 403
    assert chair_patch.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Finance gets 403 AUTH_INSUFFICIENT_ROLE on both list and PATCH.
    fin_list = await client.get(ADMIN_URL, headers=finance_headers)
    assert fin_list.status_code == 403
    assert fin_list.json()["code"] == "AUTH_INSUFFICIENT_ROLE"
    fin_patch = await client.patch(
        f"{ADMIN_URL}/{cs_req}", json={"decision": "ISSUE"}, headers=finance_headers
    )
    assert fin_patch.status_code == 403
    assert fin_patch.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Registrar ISSUE works.
    reg_issue = await client.patch(
        f"{ADMIN_URL}/{cs_req}", json={"decision": "ISSUE"}, headers=registrar_headers
    )
    assert reg_issue.status_code == 200
    assert reg_issue.json()["state"] == "ISSUED"


async def test_ac_form_005_7_service_refuses_decision_from_non_registrar(
    db: AsyncSession,
) -> None:
    """A non-Registrar position that somehow holds IssueRecords still gets 403."""
    for position in ("dean", "chairperson", "finance"):
        with pytest.raises(InsufficientRoleError):
            await records_service.decide_request(
                db,
                request_id=uuid.uuid4(),
                decision="ISSUE",
                remarks=None,
                reviewer_id=uuid.uuid4(),
                position=position,
                client_ip=None,
            )
