"""US-FORM-003: one read-only list of every request a student filed.

Each kind is stored in its owning domain's table, the way that domain writes
it; the list reads them back only through the owning clients.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from cbpupsis_api_student.domains.petitions.router import router as petitions_router
from cbpupsis_api_student.domains.petitions.sources import SOURCES
from cbpupsis_database.models.academic_standing import AcademicStandingAppeal
from cbpupsis_database.models.enrollment import (
    AddDropRequest,
    CourseWaiver,
    OverloadRequest,
)
from cbpupsis_database.models.grade_appeals import GradeAppeal
from cbpupsis_database.models.grading import StudentGrade
from cbpupsis_database.models.iam import Group
from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user
from cbpupsis_shared.domains.grading import service as grades
from cbpupsis_shared.domains.grading.schemas import (
    FinalizeGradesRequest,
    SaveGradeDraftRequest,
)
from cbpupsis_shared.domains.iam import service as iam
from cbpupsis_shared.domains.iam.constants import STUDENT_GROUP
from main import app
from scripts.seed_iam import seed
from tests.domains.grading.test_faculty_grades import grading_setup as grading_setup

URL = "/api/v1/student/petitions"
T0 = datetime(2026, 9, 1, 8, tzinfo=UTC)
REVIEWER = uuid.UUID("00000000-0000-4000-8000-00000000beef")


def at(days: int) -> datetime:
    return T0 + timedelta(days=days)


async def _posted_grade_id(db, data, enrollment_key):
    return await db.scalar(
        select(StudentGrade.id).where(
            StudentGrade.enrollment_item_id == data[enrollment_key]
        )
    )


@pytest.fixture
async def setup(db, grading_setup):
    data = dict(grading_setup)
    await seed(db)
    group = await db.scalar(select(Group).where(Group.name == STUDENT_GROUP))
    for key in ("alice_id", "bob_id"):
        await iam.add_user_to_group(db, data[key], group.id)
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
    term = data["open_term_id"]
    alice, bob = data["alice_id"], data["bob_id"]
    rows = {
        "add_drop": AddDropRequest(
            student_id=alice,
            academic_term_id=term,
            state="APPROVED",
            remarks="Approved by the department.",
            reviewed_by=REVIEWER,
            reviewed_at=at(2),
            units_before=Decimal("18"),
            units_after=Decimal("15"),
            created_at=at(1),
        ),
        "overload": OverloadRequest(
            student_id=alice,
            academic_term_id=term,
            requested_units=3,
            justification="Graduating",
            state="PENDING_DEAN",
            created_at=at(3),
        ),
        "waiver": CourseWaiver(
            student_id=alice,
            section_id=data["own_id"],
            prerequisite_course_code="COMP 101",
            condition="CONCURRENT",
            justification="Synthetic",
            state="REJECTED",
            review_remarks="Take the prerequisite first.",
            created_at=at(4),
        ),
        "standing": AcademicStandingAppeal(
            student_id=alice,
            academic_term_id=term,
            current_standing="Probation",
            appeal_reason="Medical",
            details="Synthetic",
            status="GRANTED",
            reviewed_by=REVIEWER,
            review_notes="Granted on review.",
            resolved_at=at(6),
            created_at=at(5),
        ),
        "grade_appeal": GradeAppeal(
            student_id=alice,
            section_id=data["own_id"],
            grade_id=await _posted_grade_id(db, data, "alice_enr_id"),
            faculty_id=data["faculty_id"],
            department="Computer Science",
            college="CCIS",
            posted_mark="2.00",
            reason="Synthetic",
            evidence_content_type="image/png",
            evidence_size=1,
            evidence_sha256="0" * 64,
            status="PENDING_CHAIR",
            decided_by=None,
            escalated_at=at(21),
            created_at=at(7),
        ),
        "bob_overload": OverloadRequest(
            student_id=bob,
            academic_term_id=term,
            requested_units=6,
            justification="Synthetic",
            state="REJECTED",
            review_remarks="Not eligible.",
            reviewed_by=REVIEWER,
            reviewed_at=at(9),
            created_at=at(8),
        ),
    }
    db.add_all(rows.values())
    await db.commit()
    data.update({key: row.id for key, row in rows.items()})
    return data


def as_student(data, key="alice_id"):
    principal = CurrentUser(
        id=data[key], email="student@example.test", role="student", claims={}
    )
    app.dependency_overrides[get_current_user] = lambda: principal


async def test_ac_form_003_1_every_kind_listed_newest_first_in_one_shape(client, setup):
    as_student(setup)
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert body["total"] == 5
    assert [i["kind"] for i in body["items"]] == [
        "GRADE_APPEAL",
        "STANDING_APPEAL",
        "WAIVER",
        "OVERLOAD",
        "ADD_DROP",
    ]
    for item in body["items"]:
        assert set(item) == {
            "id",
            "kind",
            "subject",
            "filedAt",
            "status",
            "step",
            "decidedAt",
            "remarks",
        }
    by_kind = {i["kind"]: i for i in body["items"]}
    assert by_kind["GRADE_APPEAL"]["subject"] == "Grade appeal: COMP 301 (BSCS 3-1)"
    assert by_kind["OVERLOAD"]["subject"] == "Overload of 3 units, 2026-2027-First"
    assert by_kind["ADD_DROP"]["subject"] == "Add and drop, 2026-2027-First"
    assert by_kind["WAIVER"]["subject"] == "Prerequisite waiver: COMP 101"
    assert by_kind["ADD_DROP"]["status"] == "APPROVED"
    assert by_kind["WAIVER"]["status"] == "REJECTED"
    assert by_kind["STANDING_APPEAL"]["status"] == "APPROVED"


async def test_ac_form_003_1_paging(client, setup):
    as_student(setup)
    page = (await client.get(URL, params={"limit": 2, "offset": 2})).json()
    assert page["total"] == 5 and (page["limit"], page["offset"]) == (2, 2)
    assert [i["kind"] for i in page["items"]] == ["WAIVER", "OVERLOAD"]
    for limit in (0, 51):
        response = await client.get(URL, params={"limit": limit})
        assert response.status_code == 400
        assert response.json()["code"] == "INVALID_INPUT"
    assert (await client.get(URL, params={"limit": 50})).status_code == 200


async def test_ac_form_003_2_decided_item_shows_decision_date_and_remarks(
    client, setup
):
    as_student(setup)
    items = {i["kind"]: i for i in (await client.get(URL)).json()["items"]}
    add_drop = items["ADD_DROP"]
    assert add_drop["decidedAt"].startswith("2026-09-03")
    assert add_drop["remarks"] == "Approved by the department."
    standing = items["STANDING_APPEAL"]
    assert standing["decidedAt"].startswith("2026-09-07")
    assert standing["remarks"] == "Granted on review."


async def test_ac_form_003_3_step_shown_without_reviewer(client, setup):
    as_student(setup)
    response = await client.get(URL)
    items = {i["kind"]: i for i in response.json()["items"]}
    assert items["GRADE_APPEAL"]["status"] == "PENDING_REVIEW"
    assert items["GRADE_APPEAL"]["step"] == "PENDING_CHAIR"
    assert items["OVERLOAD"]["step"] == "PENDING_DEAN"
    assert items["ADD_DROP"]["step"] is None
    assert str(REVIEWER) not in response.text
    assert "reviewedBy" not in response.text and "decidedBy" not in response.text
    assert "Reviewer" not in response.text


async def test_ac_form_003_4_filter_by_kind_and_status(client, setup):
    as_student(setup)
    by_kind = (await client.get(URL, params={"kind": "OVERLOAD"})).json()
    assert [i["kind"] for i in by_kind["items"]] == ["OVERLOAD"]
    by_status = (await client.get(URL, params={"status": "PENDING_REVIEW"})).json()
    assert {i["kind"] for i in by_status["items"]} == {"OVERLOAD", "GRADE_APPEAL"}
    both = await client.get(URL, params={"kind": "WAIVER", "status": "APPROVED"})
    assert both.json()["total"] == 0
    assert (await client.get(URL)).json()["total"] == 5


@pytest.mark.parametrize(
    "params", [{"kind": "PETITION"}, {"status": "PENDING_DEAN"}, {"kind": "add_drop"}]
)
async def test_ac_form_003_4_unknown_filter_value_400(client, setup, params):
    as_student(setup)
    response = await client.get(URL, params=params)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "INVALID_INPUT"
    assert response.json()["field"] == next(iter(params))


async def test_ac_form_003_kind_not_on_dev_is_left_out(client, setup):
    # Shift (US-FORM-004) and records (US-FORM-005) requests are not on dev:
    # no source, no item, and filtering by them is an unknown kind.
    assert set(SOURCES) == {
        "ADD_DROP",
        "OVERLOAD",
        "WAIVER",
        "GRADE_APPEAL",
        "STANDING_APPEAL",
    }
    as_student(setup)
    for kind in ("SHIFT", "RECORDS"):
        response = await client.get(URL, params={"kind": kind})
        assert response.status_code == 400
    assert "allowed" in response.json()
    assert "SHIFT" not in response.json()["allowed"]


async def test_ac_form_003_5_no_requests_empty_list(client, db, setup):
    as_student(setup, "dropped_id")
    group = await db.scalar(select(Group).where(Group.name == STUDENT_GROUP))
    await iam.add_user_to_group(db, setup["dropped_id"], group.id)
    await db.commit()
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


async def test_ac_form_003_6_student_a_never_sees_student_b_items(client, setup):
    as_student(setup)
    alice = await client.get(URL)
    assert str(setup["bob_overload"]) not in alice.text
    as_student(setup, "bob_id")
    bob = (await client.get(URL)).json()
    assert [i["id"] for i in bob["items"]] == [str(setup["bob_overload"])]
    assert bob["items"][0]["status"] == "REJECTED"
    # Asking the owning form for Alice's appeal by id is not found for Bob.
    other = await client.get(f"/api/v1/student/grade-appeals/{setup['grade_appeal']}")
    assert other.status_code == 404


def test_ac_form_003_7_router_files_nothing():
    methods = {m for route in petitions_router.routes for m in route.methods}
    assert methods == {"GET"}
    assert not methods & {"POST", "PUT", "PATCH", "DELETE"}


async def test_petitions_permission_seeded_for_students(db, setup):
    granted = await iam.get_effective_permissions(db, setup["alice_id"])
    assert "ReadOwnPetition" in granted
