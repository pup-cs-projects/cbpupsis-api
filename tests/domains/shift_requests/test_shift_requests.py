"""US-FORM-004 (#203 / #204) shift request workflow tests.

Covers AC-FORM-004.1 through AC-FORM-004.8:
- AC-FORM-004.1: Filing a valid shift request (201 PENDING_RELEASE)
- AC-FORM-004.2: Refusing filing on open holds (409 SHIFT_HOLD_OPEN with details.holds),
  an existing open request (409 SHIFT_REQUEST_ALREADY_OPEN), and unknown program (404)
- AC-FORM-004.3: Current Dean releases or rejects with remarks
- AC-FORM-004.4: Target Dean accepts or rejects with remarks
- AC-FORM-004.5: Registrar applies in one transaction, changing program & curriculum
  version with one audit row containing old and new values
- AC-FORM-004.6: Out-of-order decisions (409 APPROVAL_OUT_OF_ORDER), terminal decisions
  (409 REQUEST_ALREADY_DECIDED), and missing remarks (422 DECISION_REMARKS_REQUIRED)
- AC-FORM-004.7: Role and scope matrix for Dean, Chair, Registrar, Finance, and Student
- AC-FORM-004.8: Each decision queues one outbox email with step and remarks
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.billing import StudentHold
from cbpupsis_database.models.curriculum import Curriculum, Program
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.outbox import OutboxMessage
from cbpupsis_database.models.shift_requests import ShiftRequest
from cbpupsis_database.models.users import AdminProfile, StudentProfile, User
from cbpupsis_shared.domains.auth.constants import ROLE_ADMIN, ROLE_STUDENT
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.auth.service.tokens import issue_role_session
from cbpupsis_shared.domains.curriculum import client as curriculum_client
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    ADMIN_GROUP,
    STUDENT_GROUP,
)
from cbpupsis_shared.domains.shift_requests.constants import (
    SHIFT_REQUEST_DECIDED_EVENT,
)
from cbpupsis_shared.domains.users.constants import POSITION_GROUPS
from scripts import seed_demo, seed_iam

STUDENT_SHIFT = "/api/v1/student/shift-requests"
ADMIN_SHIFT = "/api/v1/admin/shift-requests"
PASSWORD = "Shift-Test-Password-123!"


async def _group_id(db: AsyncSession, name: str) -> uuid.UUID:
    group = await db.scalar(select(Group).where(Group.name == name))
    assert group is not None
    return group.id


async def _make_admin(
    db: AsyncSession,
    *,
    email: str,
    position: str,
    department: str | None = None,
    college: str | None = None,
) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        full_name=f"Admin {position.title()}",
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
    await iam_service.add_user_to_group(db, user.id, await _group_id(db, ADMIN_GROUP))
    pos_group = POSITION_GROUPS.get(position)
    if pos_group is not None:
        await iam_service.add_user_to_group(db, user.id, await _group_id(db, pos_group))
    await iam_service.stage_admin_position_policies(db, [(user.id, position)])
    await db.commit()
    pair = await issue_role_session(
        db,
        user.id,
        role=ROLE_ADMIN,
        ip_address="127.0.0.1",
        mfa=True,
        claims={
            "position": position,
            "department_id": department,
            "college_id": college,
        },
    )
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def _make_student(
    db: AsyncSession,
    *,
    email: str,
    student_number: str,
    program_id: uuid.UUID,
    curriculum_id: uuid.UUID | None,
    full_name: str = "Juan Dela Cruz",
) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        full_name=full_name,
        password_hash=hash_password(PASSWORD),
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    await db.flush()
    db.add(
        StudentProfile(
            user_id=user.id,
            student_number=student_number,
            program_id=program_id,
            curriculum_id=curriculum_id,
            year_level=2,
            enrollment_status="enrolled",
        )
    )
    await iam_service.add_user_to_group(db, user.id, await _group_id(db, STUDENT_GROUP))
    await db.commit()
    pair = await issue_role_session(
        db,
        user.id,
        role=ROLE_STUDENT,
        ip_address="127.0.0.1",
        mfa=False,
    )
    return user, {"Authorization": f"Bearer {pair.access_token}"}


@pytest.fixture
async def shift_env(db: AsyncSession) -> dict[str, object]:
    await seed_iam.seed(db)

    prog_a = Program(
        code="BSCS",
        name="Bachelor of Science in Computer Science",
        department="Computer Science",
        college="CCIS",
        total_units_required=Decimal("150.0"),
        is_active=True,
    )
    prog_b = Program(
        code="BSBA",
        name="Bachelor of Science in Business Administration",
        department="Management",
        college="CBA",
        total_units_required=Decimal("140.0"),
        is_active=True,
    )
    prog_c = Program(
        code="BSCE",
        name="Bachelor of Science in Civil Engineering",
        department="Civil Engineering",
        college="CE",
        total_units_required=Decimal("160.0"),
        is_active=True,
    )
    db.add_all([prog_a, prog_b, prog_c])
    await db.flush()

    curr_a_2024 = Curriculum(
        program_id=prog_a.id,
        curriculum_year="2024",
        effective_admission_year=2024,
        is_active=True,
    )
    curr_b_2022 = Curriculum(
        program_id=prog_b.id,
        curriculum_year="2022",
        effective_admission_year=2022,
        is_active=True,
    )
    curr_b_2024 = Curriculum(
        program_id=prog_b.id,
        curriculum_year="2024",
        effective_admission_year=2024,
        is_active=True,
    )
    curr_c_2024 = Curriculum(
        program_id=prog_c.id,
        curriculum_year="2024",
        effective_admission_year=2024,
        is_active=True,
    )
    db.add_all([curr_a_2024, curr_b_2022, curr_b_2024, curr_c_2024])
    await db.flush()

    now = datetime.now(UTC)
    current_term = AcademicTerm(
        academic_year="2026-2027",
        semester="First Semester",
        term_type="REGULAR",
        start_date=date(2026, 8, 1),
        end_date=date(2026, 12, 15),
        is_current=True,
        regular_enrollment_start=now - timedelta(days=30),
        regular_enrollment_end=now + timedelta(days=30),
        add_drop_deadline=now + timedelta(days=15),
        grade_submission_deadline=now + timedelta(days=90),
    )
    next_term = AcademicTerm(
        academic_year="2026-2027",
        semester="Second Semester",
        term_type="REGULAR",
        start_date=date(2027, 1, 15),
        end_date=date(2027, 5, 30),
        is_current=False,
        regular_enrollment_start=now + timedelta(days=120),
        regular_enrollment_end=now + timedelta(days=150),
        add_drop_deadline=now + timedelta(days=140),
        grade_submission_deadline=now + timedelta(days=240),
    )
    db.add_all([current_term, next_term])
    await db.flush()

    student_a, student_a_headers = await _make_student(
        db,
        email="student.a@example.edu",
        student_number="2024-00001-MN-0",
        program_id=prog_a.id,
        curriculum_id=curr_a_2024.id,
        full_name="Alice Shifter",
    )
    student_b, student_b_headers = await _make_student(
        db,
        email="student.b@example.edu",
        student_number="2024-00002-MN-0",
        program_id=prog_b.id,
        curriculum_id=curr_b_2024.id,
        full_name="Bob Other",
    )

    dean_ccis, dean_ccis_headers = await _make_admin(
        db, email="dean.ccis@example.edu", position="dean", college="CCIS"
    )
    dean_cba, dean_cba_headers = await _make_admin(
        db, email="dean.cba@example.edu", position="dean", college="CBA"
    )
    dean_ce, dean_ce_headers = await _make_admin(
        db, email="dean.ce@example.edu", position="dean", college="CE"
    )
    chair_cs, chair_cs_headers = await _make_admin(
        db,
        email="chair.cs@example.edu",
        position="chairperson",
        department="Computer Science",
        college="CCIS",
    )
    chair_ce, chair_ce_headers = await _make_admin(
        db,
        email="chair.ce@example.edu",
        position="chairperson",
        department="Civil Engineering",
        college="CE",
    )
    registrar, registrar_headers = await _make_admin(
        db, email="registrar@example.edu", position="registrar"
    )
    finance, finance_headers = await _make_admin(
        db, email="finance@example.edu", position="finance"
    )

    return {
        "prog_a": prog_a,
        "prog_b": prog_b,
        "prog_c": prog_c,
        "curr_a_2024": curr_a_2024,
        "curr_b_2022": curr_b_2022,
        "curr_b_2024": curr_b_2024,
        "curr_c_2024": curr_c_2024,
        "current_term": current_term,
        "next_term": next_term,
        "student_a": student_a,
        "student_a_headers": student_a_headers,
        "student_b": student_b,
        "student_b_headers": student_b_headers,
        "dean_ccis": dean_ccis,
        "dean_ccis_headers": dean_ccis_headers,
        "dean_cba": dean_cba,
        "dean_cba_headers": dean_cba_headers,
        "dean_ce": dean_ce,
        "dean_ce_headers": dean_ce_headers,
        "chair_cs": chair_cs,
        "chair_cs_headers": chair_cs_headers,
        "chair_ce": chair_ce,
        "chair_ce_headers": chair_ce_headers,
        "registrar": registrar,
        "registrar_headers": registrar_headers,
        "finance": finance,
        "finance_headers": finance_headers,
    }


async def test_ac_form_004_1_student_files_valid_shift_request(
    client: AsyncClient, shift_env: dict[str, object]
) -> None:
    headers = shift_env["student_a_headers"]
    resp = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Career realignment"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["state"] == "PENDING_RELEASE"
    assert body["currentProgramCode"] == "BSCS"
    assert body["targetProgramCode"] == "BSBA"
    assert body["reason"] == "Career realignment"

    read_resp = await client.get(
        f"{STUDENT_SHIFT}/{body['requestId']}", headers=headers
    )
    assert read_resp.status_code == 200, read_resp.text
    assert read_resp.json()["requestId"] == body["requestId"]
    assert read_resp.json()["state"] == "PENDING_RELEASE"


async def test_student_lists_active_target_programs_except_own(
    client: AsyncClient, db: AsyncSession, shift_env: dict[str, object]
) -> None:
    db.add(
        Program(
            code="BSOLD",
            name="Bachelor of Science in a Closed Program",
            department="Closed",
            college="CBA",
            total_units_required=Decimal("140.0"),
            is_active=False,
        )
    )
    await db.flush()

    resp = await client.get(
        f"{STUDENT_SHIFT}/programs", headers=shift_env["student_a_headers"]
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Own program (BSCS) and inactive programs are left out; sorted by code.
    assert [row["code"] for row in body] == ["BSBA", "BSCE"]
    assert body[0] == {
        "id": str(shift_env["prog_b"].id),
        "code": "BSBA",
        "name": "Bachelor of Science in Business Administration",
        "department": "Management",
        "college": "CBA",
    }

    anonymous = await client.get(f"{STUDENT_SHIFT}/programs")
    assert anonymous.status_code == 401


async def test_ac_form_004_2_refuses_hold_open_duplicate_and_unknown_program(
    client: AsyncClient, db: AsyncSession, shift_env: dict[str, object]
) -> None:
    student_a: User = shift_env["student_a"]  # type: ignore[assignment]
    student_a_id = student_a.id
    headers = shift_env["student_a_headers"]

    # Unknown program -> 404 RESOURCE_NOT_FOUND
    unknown_resp = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "NOPE", "reason": "Test"},
        headers=headers,
    )
    assert unknown_resp.status_code == 404
    assert unknown_resp.json()["code"] == "RESOURCE_NOT_FOUND"

    # Open hold -> 409 SHIFT_HOLD_OPEN with details.holds[]
    hold = StudentHold(
        student_id=student_a_id,
        hold_type="LIBRARY",
        office="University Library",
        description="Unreturned textbook",
        blocks_enrollment=True,
    )
    db.add(hold)
    await db.commit()

    hold_resp = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Career realignment"},
        headers=headers,
    )
    assert hold_resp.status_code == 409, hold_resp.text
    assert hold_resp.json()["code"] == "SHIFT_HOLD_OPEN"
    assert len(hold_resp.json()["details"]["holds"]) == 1
    assert hold_resp.json()["details"]["holds"][0]["office"] == "University Library"

    # Clear hold and file successfully, then attempt a second open filing
    hold.resolved_at = datetime.now(UTC)
    await db.commit()

    first = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Career realignment"},
        headers=headers,
    )
    assert first.status_code == 201, first.text

    dup = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSCE", "reason": "Another program"},
        headers=headers,
    )
    assert dup.status_code == 409, dup.text
    assert dup.json()["code"] == "SHIFT_REQUEST_ALREADY_OPEN"
    assert dup.json()["details"]["requestId"] == first.json()["requestId"]


async def test_ac_form_004_3_and_4_dean_release_accept_and_reject(
    client: AsyncClient, shift_env: dict[str, object]
) -> None:
    filed = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Interest in management"},
        headers=shift_env["student_a_headers"],
    )
    assert filed.status_code == 201
    req_id = filed.json()["requestId"]

    # Step 1: Current Dean (CCIS) releases -> PENDING_ACCEPTANCE
    rel = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "RELEASE", "remarks": "Cleared by CCIS"},
        headers=shift_env["dean_ccis_headers"],
    )
    assert rel.status_code == 200, rel.text
    assert rel.json()["state"] == "PENDING_ACCEPTANCE"
    assert rel.json()["releaseRemarks"] == "Cleared by CCIS"

    # Step 2: Target Dean (CBA) accepts -> PENDING_REGISTRAR
    acc = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "ACCEPT", "remarks": "Accepted by CBA"},
        headers=shift_env["dean_cba_headers"],
    )
    assert acc.status_code == 200, acc.text
    assert acc.json()["state"] == "PENDING_REGISTRAR"
    assert acc.json()["acceptanceRemarks"] == "Accepted by CBA"

    # A second student files and is rejected at PENDING_RELEASE -> REJECTED
    filed_b = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSCE", "reason": "Prefer engineering"},
        headers=shift_env["student_b_headers"],
    )
    assert filed_b.status_code == 201
    req_b_id = filed_b.json()["requestId"]

    rej = await client.patch(
        f"{ADMIN_SHIFT}/{req_b_id}",
        json={"decision": "REJECT", "remarks": "Insufficient standing"},
        headers=shift_env["dean_cba_headers"],
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["state"] == "REJECTED"
    assert rej.json()["rejectedStep"] == "PENDING_RELEASE"
    assert rej.json()["rejectionRemarks"] == "Insufficient standing"


async def test_ac_form_004_5_registrar_apply_updates_profile_and_audits_atomically(
    client: AsyncClient,
    db: AsyncSession,
    shift_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_a: User = shift_env["student_a"]  # type: ignore[assignment]
    prog_a: Program = shift_env["prog_a"]  # type: ignore[assignment]
    prog_b: Program = shift_env["prog_b"]  # type: ignore[assignment]
    curr_a_2024: Curriculum = shift_env["curr_a_2024"]  # type: ignore[assignment]
    curr_b_2024: Curriculum = shift_env["curr_b_2024"]  # type: ignore[assignment]
    next_term: AcademicTerm = shift_env["next_term"]  # type: ignore[assignment]

    filed = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Shift to BSBA"},
        headers=shift_env["student_a_headers"],
    )
    req_id = uuid.UUID(filed.json()["requestId"])

    await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_ccis_headers"],
    )
    await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_cba_headers"],
    )

    applied = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "APPLY", "remarks": "Effective next semester"},
        headers=shift_env["registrar_headers"],
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["state"] == "APPLIED"
    assert body["targetCurriculumId"] == str(curr_b_2024.id)
    assert body["effectiveTermId"] == str(next_term.id)

    profile = await db.get(StudentProfile, student_a.id, populate_existing=True)
    assert profile is not None
    assert profile.program_id == prog_b.id
    assert profile.curriculum_id == curr_b_2024.id

    audit_rows = list(
        await db.scalars(
            select(AuditEntry).where(
                AuditEntry.action == "shift_requests.applied",
                AuditEntry.target_id == str(req_id),
            )
        )
    )
    assert len(audit_rows) == 1
    assert audit_rows[0].prior_state["programId"] == str(prog_a.id)
    assert audit_rows[0].prior_state["curriculumId"] == str(curr_a_2024.id)
    assert audit_rows[0].new_state["programId"] == str(prog_b.id)
    assert audit_rows[0].new_state["curriculumId"] == str(curr_b_2024.id)

    # Atomicity check: if staging the student profile fails mid-APPLY, nothing commits.
    filed_2 = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSCE", "reason": "Second shift"},
        headers=shift_env["student_b_headers"],
    )
    req_2_id = uuid.UUID(filed_2.json()["requestId"])
    await client.patch(
        f"{ADMIN_SHIFT}/{req_2_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_cba_headers"],
    )
    await client.patch(
        f"{ADMIN_SHIFT}/{req_2_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_ce_headers"],
    )

    async def _boom(*args, **kwargs):
        raise RuntimeError("simulated profile write failure")

    monkeypatch.setattr(
        "cbpupsis_shared.domains.users.client.stage_update_student_program",
        _boom,
    )
    with pytest.raises(RuntimeError, match="simulated profile write failure"):
        await client.patch(
            f"{ADMIN_SHIFT}/{req_2_id}",
            json={"decision": "APPLY"},
            headers=shift_env["registrar_headers"],
        )
    row_2 = await db.get(ShiftRequest, req_2_id, populate_existing=True)
    assert row_2 is not None
    assert row_2.state == "PENDING_REGISTRAR"
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AuditEntry)
            .where(
                AuditEntry.action == "shift_requests.applied",
                AuditEntry.target_id == str(req_2_id),
            )
        )
        == 0
    )


async def test_ac_form_004_6_step_order_remarks_and_terminal_guards(
    client: AsyncClient, shift_env: dict[str, object]
) -> None:
    filed = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Shift"},
        headers=shift_env["student_a_headers"],
    )
    req_id = filed.json()["requestId"]

    # Target Dean cannot ACCEPT while still PENDING_RELEASE -> 409 APPROVAL_OUT_OF_ORDER
    wrong_step = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_cba_headers"],
    )
    assert wrong_step.status_code == 409
    assert wrong_step.json()["code"] == "APPROVAL_OUT_OF_ORDER"

    # Target Dean cannot RELEASE either -> 409 APPROVAL_OUT_OF_ORDER
    wrong_dean_release = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_cba_headers"],
    )
    assert wrong_dean_release.status_code == 409
    assert wrong_dean_release.json()["code"] == "APPROVAL_OUT_OF_ORDER"

    # Reject without remarks -> 422 DECISION_REMARKS_REQUIRED
    blank_reject = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "REJECT", "remarks": "   "},
        headers=shift_env["dean_ccis_headers"],
    )
    assert blank_reject.status_code == 422
    assert blank_reject.json()["code"] == "DECISION_REMARKS_REQUIRED"

    # Valid release, then current Dean tries ACCEPT -> 409 APPROVAL_OUT_OF_ORDER
    rel = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_ccis_headers"],
    )
    assert rel.status_code == 200

    wrong_dean_accept = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_ccis_headers"],
    )
    assert wrong_dean_accept.status_code == 409
    assert wrong_dean_accept.json()["code"] == "APPROVAL_OUT_OF_ORDER"

    # Reject at PENDING_ACCEPTANCE, then try deciding again -> 409
    rej = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "REJECT", "remarks": "Quota reached"},
        headers=shift_env["dean_cba_headers"],
    )
    assert rej.status_code == 200
    assert rej.json()["state"] == "REJECTED"

    after_terminal = await client.patch(
        f"{ADMIN_SHIFT}/{req_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_cba_headers"],
    )
    assert after_terminal.status_code == 409
    assert after_terminal.json()["code"] == "REQUEST_ALREADY_DECIDED"


async def test_ac_form_004_7_role_and_scope_matrix(
    client: AsyncClient, shift_env: dict[str, object]
) -> None:
    # Request 1: Student A (CS/CCIS -> BSBA/CBA)
    r1 = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Shift to BSBA"},
        headers=shift_env["student_a_headers"],
    )
    req1_id = r1.json()["requestId"]

    # Request 2: Student B (Management/CBA -> BSCE/CE)
    r2 = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSCE", "reason": "Shift to BSCE"},
        headers=shift_env["student_b_headers"],
    )
    req2_id = r2.json()["requestId"]

    # Dean of CCIS sees only req1; RELEASE on req2 (leaving CBA -> CE) is 404
    dean_list = await client.get(ADMIN_SHIFT, headers=shift_env["dean_ccis_headers"])
    assert dean_list.status_code == 200
    assert [item["requestId"] for item in dean_list.json()] == [req1_id]

    dean_other = await client.patch(
        f"{ADMIN_SHIFT}/{req2_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_ccis_headers"],
    )
    assert dean_other.status_code == 404
    assert dean_other.json()["code"] == "RESOURCE_NOT_FOUND"

    # Chair sees own-department only; any PATCH returns 403 AUTH_INSUFFICIENT_ROLE
    chair_cs_list = await client.get(ADMIN_SHIFT, headers=shift_env["chair_cs_headers"])
    assert chair_cs_list.status_code == 200
    assert [item["requestId"] for item in chair_cs_list.json()] == [req1_id]

    chair_ce_list = await client.get(ADMIN_SHIFT, headers=shift_env["chair_ce_headers"])
    assert chair_ce_list.status_code == 200
    assert [item["requestId"] for item in chair_ce_list.json()] == [req2_id]

    chair_patch = await client.patch(
        f"{ADMIN_SHIFT}/{req1_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["chair_cs_headers"],
    )
    assert chair_patch.status_code == 403
    assert chair_patch.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Registrar sees all; RELEASE and ACCEPT return 403; APPLY works
    reg_list = await client.get(ADMIN_SHIFT, headers=shift_env["registrar_headers"])
    assert reg_list.status_code == 200
    assert {item["requestId"] for item in reg_list.json()} == {req1_id, req2_id}

    for forbidden_decision in ("RELEASE", "ACCEPT"):
        reg_forbidden = await client.patch(
            f"{ADMIN_SHIFT}/{req1_id}",
            json={"decision": forbidden_decision},
            headers=shift_env["registrar_headers"],
        )
        assert reg_forbidden.status_code == 403
        assert reg_forbidden.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Move req1 to PENDING_REGISTRAR, then Registrar APPLY works
    await client.patch(
        f"{ADMIN_SHIFT}/{req1_id}",
        json={"decision": "RELEASE"},
        headers=shift_env["dean_ccis_headers"],
    )
    await client.patch(
        f"{ADMIN_SHIFT}/{req1_id}",
        json={"decision": "ACCEPT"},
        headers=shift_env["dean_cba_headers"],
    )
    reg_apply = await client.patch(
        f"{ADMIN_SHIFT}/{req1_id}",
        json={"decision": "APPLY"},
        headers=shift_env["registrar_headers"],
    )
    assert reg_apply.status_code == 200
    assert reg_apply.json()["state"] == "APPLIED"

    # Finance admin has no ReadShiftRequest -> 403 AUTH_INSUFFICIENT_ROLE
    fin_list = await client.get(ADMIN_SHIFT, headers=shift_env["finance_headers"])
    assert fin_list.status_code == 403
    assert fin_list.json()["code"] == "AUTH_INSUFFICIENT_ROLE"

    # Student calling admin list -> 403; reading another student's request -> 404
    stu_admin = await client.get(ADMIN_SHIFT, headers=shift_env["student_a_headers"])
    assert stu_admin.status_code == 403

    stu_other = await client.get(
        f"{STUDENT_SHIFT}/{req2_id}",
        headers=shift_env["student_a_headers"],
    )
    assert stu_other.status_code == 404
    assert stu_other.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_form_004_8_each_decision_queues_one_email_with_step_and_remarks(
    client: AsyncClient,
    db: AsyncSession,
    shift_env: dict[str, object],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    student_a: User = shift_env["student_a"]  # type: ignore[assignment]

    filed = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Shift to BSBA"},
        headers=shift_env["student_a_headers"],
    )
    req_id = filed.json()["requestId"]

    steps = [
        (
            shift_env["dean_ccis_headers"],
            {"decision": "RELEASE", "remarks": "Good standing confirmed"},
        ),
        (
            shift_env["dean_cba_headers"],
            {"decision": "ACCEPT", "remarks": "Slot reserved"},
        ),
        (
            shift_env["registrar_headers"],
            {"decision": "APPLY", "remarks": "Program updated for next term"},
        ),
    ]

    for idx, (headers, body) in enumerate(steps, start=1):
        resp = await client.patch(
            f"{ADMIN_SHIFT}/{req_id}",
            json=body,
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        queued = list(
            await db.scalars(
                select(OutboxMessage).where(
                    OutboxMessage.event_name == SHIFT_REQUEST_DECIDED_EVENT
                )
            )
        )
        assert len(queued) == idx

    await drain_outbox()
    student_emails = [m for m in sent_emails if m["to"] == student_a.email]
    assert len(student_emails) == 3
    assert "Pending Release" in student_emails[0]["body"]
    assert "Good standing confirmed" in student_emails[0]["body"]
    assert "Pending Acceptance" in student_emails[1]["body"]
    assert "Slot reserved" in student_emails[1]["body"]
    assert "Pending Registrar" in student_emails[2]["body"]
    assert "Program updated for next term" in student_emails[2]["body"]


async def test_ac_form_004_7_dean_lists_requests_leaving_or_entering_own_college(
    client: AsyncClient, shift_env: dict[str, object]
) -> None:
    # Request 1 leaves CCIS and enters CBA; request 2 leaves CBA and enters CE.
    r1 = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSBA", "reason": "Shift to BSBA"},
        headers=shift_env["student_a_headers"],
    )
    r2 = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": "BSCE", "reason": "Shift to BSCE"},
        headers=shift_env["student_b_headers"],
    )
    req1_id = r1.json()["requestId"]
    req2_id = r2.json()["requestId"]

    # The CBA Dean sees the request entering CBA and the one leaving it.
    cba_list = await client.get(ADMIN_SHIFT, headers=shift_env["dean_cba_headers"])
    assert cba_list.status_code == 200
    assert {item["requestId"] for item in cba_list.json()} == {req1_id, req2_id}

    # The CE Dean sees only the request entering CE.
    ce_list = await client.get(ADMIN_SHIFT, headers=shift_env["dean_ce_headers"])
    assert ce_list.status_code == 200
    assert [item["requestId"] for item in ce_list.json()] == [req2_id]

    # A student calling the admin list gets the shared role error code.
    stu_admin = await client.get(ADMIN_SHIFT, headers=shift_env["student_a_headers"])
    assert stu_admin.status_code == 403
    assert stu_admin.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


async def _file_and_release(client, env, *, code: str, accept_by: str) -> str:
    filed = await client.post(
        STUDENT_SHIFT,
        json={"targetProgramCode": code, "reason": "Shift"},
        headers=env["student_a_headers"],
    )
    assert filed.status_code == 201, filed.text
    url = f"{ADMIN_SHIFT}/{filed.json()['requestId']}"
    for decision, headers in (("RELEASE", "dean_ccis_headers"), ("ACCEPT", accept_by)):
        moved = await client.patch(
            url, json={"decision": decision}, headers=env[headers]
        )
        assert moved.status_code == 200, moved.text
    return url


async def test_apply_to_a_program_without_a_curriculum_is_a_clear_409(
    client: AsyncClient, db: AsyncSession, shift_env: dict[str, object]
) -> None:
    # Read before the refusal: its rollback expires the fixture's rows.
    student_id = shift_env["student_a"].id  # type: ignore[attr-defined]
    old_program_id = shift_env["prog_a"].id  # type: ignore[attr-defined]
    url = await _file_and_release(
        client, shift_env, code="BSCE", accept_by="dean_ce_headers"
    )
    shift_env["curr_c_2024"].is_active = False  # type: ignore[attr-defined]
    await db.commit()

    refused = await client.patch(
        url, json={"decision": "APPLY"}, headers=shift_env["registrar_headers"]
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "SHIFT_TARGET_CURRICULUM_MISSING"
    assert refused.json()["details"] == {"targetProgramCode": "BSCE"}
    row = await db.get(
        ShiftRequest, uuid.UUID(url.rsplit("/", 1)[1]), populate_existing=True
    )
    assert row is not None
    assert row.state == "PENDING_REGISTRAR"
    profile = await db.get(StudentProfile, student_id, populate_existing=True)
    assert profile is not None
    assert profile.program_id == old_program_id


async def test_apply_succeeds_after_the_demo_curricula_are_seeded(
    client: AsyncClient, db: AsyncSession, shift_env: dict[str, object]
) -> None:
    db.add(
        Program(
            code="BSA",
            name="Bachelor of Science in Accountancy",
            department="Accountancy",
            college="CBA",
            total_units_required=Decimal("176.0"),
        )
    )
    await db.commit()
    for _ in range(2):  # the staging deploy reruns it
        await seed_demo._ensure_demo_curricula(db)

    demo = list(
        await db.scalars(
            select(Curriculum).where(
                Curriculum.curriculum_year == seed_demo.DEMO_CURRICULUM
            )
        )
    )
    assert len(demo) == 1, "BSCE already has a curriculum, so only BSA gets one"
    assert shift_env["curr_c_2024"].is_active  # type: ignore[attr-defined]
    for semester in ("First Semester", "Second Semester"):
        load = await curriculum_client.get_prescribed_load(
            db, curriculum_id=demo[0].id, year_level=1, semester=semester
        )
        assert load >= 14

    url = await _file_and_release(
        client, shift_env, code="BSA", accept_by="dean_cba_headers"
    )
    applied = await client.patch(
        url, json={"decision": "APPLY"}, headers=shift_env["registrar_headers"]
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["targetCurriculumId"] == str(demo[0].id)

    # Once a real curriculum is published, new shifts must resolve to it.
    db.add(Curriculum(program_id=demo[0].program_id, curriculum_year="2026"))
    await db.commit()
    await seed_demo._ensure_demo_curricula(db)
    await db.refresh(demo[0])
    assert demo[0].is_active is False
