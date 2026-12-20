"""US-FORM-002 grade appeals: filing, faculty decision, escalation, Chair decision.

Posted grades come from the real US-FAC-001 finalize path, and permissions from
the real seed, so the tests fail if either breaks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import func, select

from cbpupsis_api_admin.domains.admin_auth.dependencies import (
    AdminSession,
    require_admin_session,
)
from cbpupsis_api_faculty.domains.faculty_auth.dependencies import (
    require_faculty_session,
)
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.curriculum import Course
from cbpupsis_database.models.grade_appeals import GradeAppeal
from cbpupsis_database.models.grading import StudentGrade
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.outbox import OutboxMessage
from cbpupsis_database.models.users import User
from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user
from cbpupsis_shared.domains.grade_appeals import service as appeals
from cbpupsis_shared.domains.grade_appeals.constants import (
    CREATE_GRADE_APPEAL,
    DECIDE_ESCALATED_GRADE_APPEAL,
    DECIDE_GRADE_APPEAL,
    READ_GRADE_APPEAL,
)
from cbpupsis_shared.domains.grading import service as grades
from cbpupsis_shared.domains.grading.schemas import (
    FinalizeGradesRequest,
    SaveGradeDraftRequest,
)
from cbpupsis_shared.domains.iam import service as iam
from cbpupsis_shared.domains.iam.constants import (
    CHAIR_GROUP,
    DEAN_GROUP,
    FACULTY_GROUP,
    FINANCE_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
)
from main import app
from scripts.seed_iam import seed
from tests.domains.grading.test_faculty_grades import grading_setup as grading_setup

STUDENT = "/api/v1/student/grade-appeals"
FACULTY = "/api/v1/faculty/grade-appeals"
ADMIN = "/api/v1/admin/grade-appeals"
# 10:00 Manila on 2027-01-04.
FILED_AT = datetime(2027, 1, 4, 2, tzinfo=UTC)

POSITION_GROUPS = {
    "chairperson": CHAIR_GROUP,
    "dean": DEAN_GROUP,
    "registrar": REGISTRAR_GROUP,
    "finance": FINANCE_GROUP,
}


def evidence(kind: str = "PNG") -> bytes:
    stream = BytesIO()
    if kind == "PDF":
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(stream)
    else:
        Image.new("RGB", (3, 3), "white").save(stream, format=kind)
    return stream.getvalue()


async def _join(db, user_id, group_name):
    group = await db.scalar(select(Group).where(Group.name == group_name))
    await iam.add_user_to_group(db, user_id, group.id)


@pytest.fixture
async def setup(db, grading_setup, monkeypatch):
    data = dict(grading_setup)
    await seed(db)
    course = await db.get(Course, data["course_id"])
    course.department, course.college = "Computer Science", "CCIS"
    initial = await grades.get_section_grades(
        db, faculty_id=data["faculty_id"], section_id=data["own_id"]
    )
    draft = await grades.save_section_grade_draft(
        db,
        faculty_id=data["faculty_id"],
        section_id=data["own_id"],
        payload=SaveGradeDraftRequest(
            version=initial.version,
            grades=[
                {"enrollmentId": str(data["alice_enr_id"]), "finalGrade": "2.00"},
                {"enrollmentId": str(data["bob_enr_id"]), "finalGrade": "2.50"},
            ],
        ),
    )
    await grades.finalize_section_grades(
        db,
        faculty_id=data["faculty_id"],
        section_id=data["own_id"],
        payload=FinalizeGradesRequest(version=draft.version),
    )
    for student in ("alice_id", "bob_id"):
        await _join(db, data[student], STUDENT_GROUP)
    for faculty in ("faculty_id", "other_faculty_id"):
        await _join(db, data[faculty], FACULTY_GROUP)
    for position, group in POSITION_GROUPS.items():
        actor = User(email=f"appeal-{position}@example.com", password_hash="!fixture")
        db.add(actor)
        await db.flush()
        data[position] = actor.id
        await _join(db, actor.id, group)
    await db.commit()
    monkeypatch.setattr(appeals, "_now", lambda: FILED_AT)
    return data


def as_student(data, key="alice_id"):
    principal = CurrentUser(
        id=data[key], email="student@example.test", role="student", claims={}
    )
    app.dependency_overrides[get_current_user] = lambda: principal


def as_faculty(data, key="faculty_id"):
    principal = CurrentUser(
        id=data[key], email="faculty@example.test", role="faculty", claims={"mfa": True}
    )
    app.dependency_overrides[get_current_user] = lambda: principal
    app.dependency_overrides[require_faculty_session] = lambda: principal


def as_admin(data, position, department="Computer Science", college="CCIS"):
    app.dependency_overrides[require_admin_session] = lambda: AdminSession(
        id=data[position],
        email="admin@example.test",
        position=position,
        department_id=department if position == "chairperson" else None,
        college_id=college if position in {"chairperson", "dean"} else None,
    )


async def file_http(client, data, *, section="own_id", reason="Synthetic reason", **kw):
    content = kw.pop("content", evidence())
    name, mime = kw.pop("name", "evidence.png"), kw.pop("mime", "image/png")
    return await client.post(
        STUDENT,
        data={"sectionId": str(data[section]), "reason": reason},
        files={"file": (name, content, mime)},
    )


async def appeal_count(db) -> int:
    return await db.scalar(select(func.count()).select_from(GradeAppeal))


async def file_appeal(db, data, student="alice_id"):
    return await appeals.file_appeal(
        db,
        student_id=data[student],
        section_id=data["own_id"],
        reason="Synthetic reason",
        content=evidence(),
    )


async def escalate(db, days: int):
    return await appeals.escalate_overdue_appeals(
        db, as_of=FILED_AT + timedelta(days=days)
    )


async def outbox(db, event_name):
    rows = await db.scalars(
        select(OutboxMessage).where(OutboxMessage.event_name == event_name)
    )
    return [row.payload for row in rows]


# --- Filing -------------------------------------------------------------------


async def test_ac_form_002_3_not_posted_or_not_own_grade_404(client, db, setup):
    as_student(setup)
    # A section Alice never took, and one she took with no posted grade.
    for section in ("foreign_id", "closed_id"):
        response = await file_http(client, setup, section=section)
        assert response.status_code == 404, response.text
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"
    # The dropped student's enrollment in the posted section has no grade.
    as_student(setup, "dropped_id")
    await _join(db, setup["dropped_id"], STUDENT_GROUP)
    await db.commit()
    response = await file_http(client, setup)
    assert response.status_code == 404
    assert await appeal_count(db) == 0


async def test_ac_form_002_4_file_over_5_mb_413(client, db, setup):
    as_student(setup)
    oversized = evidence("PDF") + b"\0" * (5 * 1024 * 1024)
    response = await file_http(client, setup, content=oversized, name="e.pdf")
    assert response.status_code == 413, response.text
    body = response.json()
    assert body["code"] == "FILE_TOO_LARGE"
    assert body["field"] == "file" and body["maxBytes"] == 5 * 1024 * 1024
    assert await appeal_count(db) == 0


async def test_ac_form_002_4_file_at_5_mb_boundary_is_checked_by_content(
    client, db, setup
):
    as_student(setup)
    # Exactly 5 MB is within the limit, so the content check decides.
    response = await file_http(client, setup, content=b"x" * (5 * 1024 * 1024))
    assert response.status_code == 415, response.text


async def test_ac_form_002_4_content_not_pdf_jpeg_png_415(client, db, setup):
    as_student(setup)
    # The name and declared type claim PDF; the bytes are text.
    response = await file_http(
        client, setup, content=b"not a pdf", name="e.pdf", mime="application/pdf"
    )
    assert response.status_code == 415, response.text
    body = response.json()
    assert body["code"] == "UNSUPPORTED_MEDIA_TYPE"
    assert body["acceptedFormats"] == ["application/pdf", "image/jpeg", "image/png"]
    gif = BytesIO()
    Image.new("RGB", (3, 3)).save(gif, format="GIF")
    response = await file_http(client, setup, content=gif.getvalue())
    assert response.status_code == 415
    assert await appeal_count(db) == 0


async def test_ac_form_002_4_empty_reason_422(client, db, setup):
    as_student(setup)
    response = await file_http(client, setup, reason="   ")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert response.json()["field"] == "reason"
    assert await appeal_count(db) == 0


async def test_ac_form_002_5_open_appeal_for_same_grade_409(client, db, setup):
    as_student(setup)
    first = await file_http(client, setup)
    assert first.status_code == 201, first.text
    second = await file_http(client, setup)
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "GRADE_APPEAL_ALREADY_OPEN"
    assert second.json()["appealId"] == first.json()["appealId"]
    assert await appeal_count(db) == 1


async def test_ac_form_002_5_decided_appeal_allows_a_new_one(db, setup):
    appeal = await file_appeal(db, setup)
    await appeals.decide_faculty_appeal(
        db,
        faculty_id=setup["faculty_id"],
        appeal_id=appeal.appeal_id,
        decision=appeals.GradeAppealDecision(decision="REJECT", remarks="No basis."),
    )
    again = await file_appeal(db, setup)
    assert again.status == "PENDING_FACULTY"


async def test_ac_form_002_2_valid_appeal_201_pending_faculty(client, db, setup):
    as_student(setup)
    response = await file_http(
        client, setup, content=evidence("PDF"), name="x.txt", mime="text/plain"
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert body["status"] == "PENDING_FACULTY"
    assert body["evidenceContentType"] == "application/pdf"
    # AC-FORM-002.1: course, section, and posted mark come back with the appeal.
    assert body["courseCode"] == "COMP 301"
    assert body["sectionName"] == "BSCS 3-1"
    assert body["postedMark"] == "2.00"
    assert body["correctionOfEntryRequired"] is False
    row = await db.get(GradeAppeal, uuid.UUID(body["appealId"]))
    assert row.faculty_id == setup["faculty_id"]
    assert (row.department, row.college) == ("Computer Science", "CCIS")

    read = await client.get(f"{STUDENT}/{body['appealId']}")
    assert read.status_code == 200
    assert read.json()["appealId"] == body["appealId"]
    assert "decidedBy" not in read.json() and "studentId" not in read.json()
    as_student(setup, "bob_id")
    other = await client.get(f"{STUDENT}/{body['appealId']}")
    assert other.status_code == 404
    assert other.json()["code"] == "RESOURCE_NOT_FOUND"


# --- Faculty decision ---------------------------------------------------------


async def test_ac_form_002_9_faculty_outside_own_sections_404(client, db, setup):
    appeal = await file_appeal(db, setup)
    as_faculty(setup, "other_faculty_id")
    listing = await client.get(FACULTY)
    assert listing.status_code == 200
    assert listing.json()["total"] == 0
    response = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"
    assert (await db.get(GradeAppeal, appeal.appeal_id)).status == "PENDING_FACULTY"


async def test_ac_form_002_6_faculty_lists_own_section_appeals(client, db, setup):
    alice = await file_appeal(db, setup)
    bob = await file_appeal(db, setup, "bob_id")
    as_faculty(setup)
    response = await client.get(FACULTY, params={"limit": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2 and len(body["items"]) == 1
    assert body["items"][0]["appealId"] in {str(alice.appeal_id), str(bob.appeal_id)}
    assert body["items"][0]["studentNumber"] in {"2024-00101-MN-0", "2024-00102-MN-0"}


async def test_ac_form_002_6_already_decided_409(client, db, setup):
    appeal = await file_appeal(db, setup)
    as_faculty(setup)
    first = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}", json={"decision": "APPROVE"}
    )
    assert first.status_code == 200, first.text
    second = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}",
        json={"decision": "REJECT", "remarks": "Changed my mind."},
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "REQUEST_ALREADY_DECIDED"
    assert (await db.get(GradeAppeal, appeal.appeal_id)).status == "APPROVED"


async def test_ac_form_002_6_rejection_without_remarks_422(client, db, setup):
    appeal = await file_appeal(db, setup)
    as_faculty(setup)
    for body in ({"decision": "REJECT"}, {"decision": "REJECT", "remarks": "  "}):
        response = await client.patch(f"{FACULTY}/{appeal.appeal_id}", json=body)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "DECISION_REMARKS_REQUIRED"
    assert (await db.get(GradeAppeal, appeal.appeal_id)).status == "PENDING_FACULTY"


async def test_ac_form_002_6_valid_decision_sets_status_and_emails_student(
    client, db, setup, drain_outbox, sent_emails
):
    appeal = await file_appeal(db, setup)
    as_faculty(setup)
    response = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}",
        json={"decision": "REJECT", "remarks": "The exam was graded per rubric."},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "REJECTED"
    assert body["remarks"] == "The exam was graded per rubric."
    assert body["decidedAt"] is not None and body["notice"] is None
    [event] = await outbox(db, "grade_appeals.decided")
    assert event["user_id"] == str(setup["alice_id"])
    await drain_outbox()
    [mail] = [m for m in sent_emails if "Grade appeal" in m["subject"]]
    assert "rejected" in mail["body"]
    assert "The exam was graded per rubric." in mail["body"]
    assert "2.00" not in mail["body"]


async def test_ac_form_002_8_approve_never_changes_the_grade(client, db, setup):
    before = (
        await db.execute(
            select(StudentGrade.final_grade, StudentGrade.updated_at).where(
                StudentGrade.enrollment_item_id == setup["alice_enr_id"]
            )
        )
    ).one()
    appeal = await file_appeal(db, setup)
    as_faculty(setup)
    response = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "APPROVED"
    assert body["correctionOfEntryRequired"] is True
    assert "Correction of Entry" in body["notice"]
    db.expire_all()
    after = (
        await db.execute(
            select(StudentGrade.final_grade, StudentGrade.updated_at).where(
                StudentGrade.enrollment_item_id == setup["alice_enr_id"]
            )
        )
    ).one()
    assert tuple(after) == tuple(before)
    assert after.final_grade == "2.00"


# --- Escalation ---------------------------------------------------------------


async def test_ac_form_002_7_day_13_no_change(db, setup):
    appeal = await file_appeal(db, setup)
    # Late on day 13 in Manila is still day 13.
    result = await appeals.escalate_overdue_appeals(
        db, as_of=datetime(2027, 1, 17, 15, 59, tzinfo=UTC)
    )
    assert result.escalated == 0
    row = await db.get(GradeAppeal, appeal.appeal_id)
    assert row.status == "PENDING_FACULTY" and row.escalated_at is None
    assert await outbox(db, "grade_appeals.escalated") == []


async def test_ac_form_002_7_day_14_escalated_and_both_notified(db, setup):
    appeal = await file_appeal(db, setup)
    # 00:00 Manila on day 14 (filed 10:00 Manila on day 0).
    result = await appeals.escalate_overdue_appeals(
        db, as_of=datetime(2027, 1, 17, 16, 0, tzinfo=UTC)
    )
    assert result.escalated == 1
    row = await db.get(GradeAppeal, appeal.appeal_id)
    assert row.status == "PENDING_CHAIR" and row.escalated_at is not None
    recipients = {e["user_id"] for e in await outbox(db, "grade_appeals.escalated")}
    assert recipients == {str(setup["alice_id"]), str(setup["faculty_id"])}
    # A second run the same day changes nothing.
    assert (await escalate(db, 14)).escalated == 0


async def test_ac_form_002_7_faculty_cannot_decide_after_escalation(client, db, setup):
    appeal = await file_appeal(db, setup)
    await escalate(db, 14)
    as_faculty(setup)
    response = await client.patch(
        f"{FACULTY}/{appeal.appeal_id}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "REQUEST_ALREADY_DECIDED"


# --- Admin list and decision, one test per role --------------------------------


@pytest.fixture
async def escalated(db, setup):
    """Alice's appeal is a CS (CCIS) course; Bob's is moved to another college."""
    alice = await file_appeal(db, setup)
    bob = await file_appeal(db, setup, "bob_id")
    row = await db.get(GradeAppeal, bob.appeal_id)
    row.department, row.college = "Civil Engineering", "CE"
    await db.commit()
    await escalate(db, 14)
    return {"cs": alice.appeal_id, "ce": bob.appeal_id}


async def test_ac_form_002_9_chair_cannot_take_an_appeal_before_escalation(
    client, db, setup
):
    appeal = await file_appeal(db, setup)
    as_admin(setup, "chairperson")
    assert (await client.get(ADMIN)).json()["total"] == 0
    response = await client.patch(
        f"{ADMIN}/{appeal.appeal_id}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 404
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_form_002_9_chair_sees_and_decides_own_department_only(
    client, db, setup, escalated
):
    as_admin(setup, "chairperson")
    listing = await client.get(ADMIN)
    assert listing.status_code == 200, listing.text
    assert [i["appealId"] for i in listing.json()["items"]] == [str(escalated["cs"])]
    assert listing.json()["items"][0]["status"] == "PENDING_CHAIR"

    other = await client.patch(
        f"{ADMIN}/{escalated['ce']}", json={"decision": "APPROVE"}
    )
    assert other.status_code == 404, other.text
    assert other.json()["code"] == "RESOURCE_NOT_FOUND"
    no_remarks = await client.patch(
        f"{ADMIN}/{escalated['cs']}", json={"decision": "REJECT"}
    )
    assert no_remarks.status_code == 422
    assert no_remarks.json()["code"] == "DECISION_REMARKS_REQUIRED"

    decided = await client.patch(
        f"{ADMIN}/{escalated['cs']}", json={"decision": "APPROVE", "remarks": "Ok."}
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "APPROVED"
    assert "Correction of Entry" in decided.json()["notice"]
    [nudge] = await outbox(db, "grade_appeals.correction_required")
    assert nudge["user_id"] == str(setup["faculty_id"])

    again = await client.patch(
        f"{ADMIN}/{escalated['cs']}", json={"decision": "APPROVE"}
    )
    assert again.status_code == 409
    assert again.json()["code"] == "REQUEST_ALREADY_DECIDED"


async def test_ac_form_002_9_dean_reads_own_college_and_cannot_decide(
    client, db, setup, escalated
):
    as_admin(setup, "dean")
    listing = await client.get(ADMIN)
    assert listing.status_code == 200, listing.text
    assert [i["appealId"] for i in listing.json()["items"]] == [str(escalated["cs"])]
    response = await client.patch(
        f"{ADMIN}/{escalated['cs']}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


async def test_ac_form_002_9_registrar_reads_every_escalated_and_cannot_decide(
    client, db, setup, escalated
):
    as_admin(setup, "registrar")
    listing = await client.get(ADMIN)
    assert listing.status_code == 200, listing.text
    assert {i["appealId"] for i in listing.json()["items"]} == {
        str(escalated["cs"]),
        str(escalated["ce"]),
    }
    assert listing.json()["total"] == 2
    response = await client.patch(
        f"{ADMIN}/{escalated['cs']}", json={"decision": "APPROVE"}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


async def test_ac_form_002_9_other_admin_role_403(client, db, setup, escalated):
    as_admin(setup, "finance")
    response = await client.get(ADMIN)
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


# --- Evidence download ---------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "mime", "extension"),
    [
        ("PDF", "application/pdf", "pdf"),
        ("JPEG", "image/jpeg", "jpg"),
        ("PNG", "image/png", "png"),
    ],
)
async def test_faculty_of_record_downloads_the_evidence(
    client, db, setup, kind, mime, extension
):
    content = evidence(kind)
    appeal = await appeals.file_appeal(
        db,
        student_id=setup["alice_id"],
        section_id=setup["own_id"],
        reason="Synthetic reason",
        content=content,
    )
    url = f"{FACULTY}/{appeal.appeal_id}/evidence"
    as_faculty(setup)
    response = await client.get(url)
    assert response.status_code == 200, response.text
    assert response.content == content
    assert response.headers["content-type"] == mime
    assert response.headers["content-disposition"] == (
        f'attachment; filename="grade-appeal-evidence.{extension}"'
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"

    as_faculty(setup, "other_faculty_id")
    other = await client.get(url)
    assert other.status_code == 404
    assert other.json()["code"] == "RESOURCE_NOT_FOUND"
    missing = await client.get(f"{FACULTY}/{uuid.uuid4()}/evidence")
    assert missing.status_code == 404


async def test_a_student_cannot_download_through_the_staff_routes(client, db, setup):
    appeal = await file_appeal(db, setup)
    as_student(setup)
    for base in (FACULTY, ADMIN):
        response = await client.get(f"{base}/{appeal.appeal_id}/evidence")
        assert response.status_code in {401, 403}, response.text
        assert response.headers["content-type"].startswith("application/")
        assert b"PNG" not in response.content


async def test_admin_downloads_only_escalated_evidence_in_scope(
    client, db, setup, escalated
):
    async def status(position, key, **scope):
        as_admin(setup, position, **scope)
        response = await client.get(f"{ADMIN}/{escalated[key]}/evidence")
        if response.status_code == 200:
            assert response.content == evidence()
            assert response.headers["content-disposition"].endswith(
                'filename="grade-appeal-evidence.png"'
            )
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
        return response.status_code

    assert await status("chairperson", "cs") == 200
    assert await status("chairperson", "ce") == 404
    assert await status("chairperson", "cs", department=None) == 404
    assert await status("dean", "cs") == 200
    assert await status("dean", "ce") == 404
    assert await status("dean", "cs", college=None) == 404
    assert await status("registrar", "ce") == 200
    assert await status("finance", "cs") == 403


async def test_admin_cannot_download_before_escalation(client, db, setup):
    appeal = await file_appeal(db, setup)
    as_admin(setup, "registrar")
    response = await client.get(f"{ADMIN}/{appeal.appeal_id}/evidence")
    assert response.status_code == 404


# --- Audit and permissions ----------------------------------------------------


async def test_ac_form_002_every_status_change_is_audited(db, setup, monkeypatch):
    appeal = await file_appeal(db, setup)
    await escalate(db, 14)
    monkeypatch.setattr(appeals, "_now", lambda: FILED_AT + timedelta(days=15))
    await appeals.decide_escalated_appeal(
        db,
        actor_id=setup["chairperson"],
        position="chairperson",
        department="Computer Science",
        college="CCIS",
        appeal_id=appeal.appeal_id,
        decision=appeals.GradeAppealDecision(decision="REJECT", remarks="No basis."),
    )
    rows = list(
        await db.scalars(
            select(AuditEntry)
            .where(AuditEntry.target_id == str(appeal.appeal_id))
            .order_by(AuditEntry.occurred_at, AuditEntry.action)
        )
    )
    assert [
        (r.action, r.actor_id, r.prior_state["status"], r.new_state["status"])
        for r in rows
    ] == [
        ("grade_appeals.filed", setup["alice_id"], None, "PENDING_FACULTY"),
        ("grade_appeals.escalated", None, "PENDING_FACULTY", "PENDING_CHAIR"),
        ("grade_appeals.decided", setup["chairperson"], "PENDING_CHAIR", "REJECTED"),
    ]
    assert all(r.occurred_at is not None for r in rows)
    assert all(r.payload["remarks"] == "[MASKED]" for r in rows)


async def test_grade_appeal_permissions_seeded_per_role(db, setup):
    async def actions(user_id):
        return await iam.get_effective_permissions(db, user_id)

    assert CREATE_GRADE_APPEAL in await actions(setup["alice_id"])
    assert DECIDE_GRADE_APPEAL in await actions(setup["faculty_id"])
    chair = await actions(setup["chairperson"])
    assert {READ_GRADE_APPEAL, DECIDE_ESCALATED_GRADE_APPEAL} <= chair
    for position in ("dean", "registrar"):
        granted = await actions(setup[position])
        assert READ_GRADE_APPEAL in granted
        assert DECIDE_ESCALATED_GRADE_APPEAL not in granted
    assert READ_GRADE_APPEAL not in await actions(setup["finance"])
