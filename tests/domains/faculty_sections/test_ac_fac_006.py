"""US-FAC-006: the faculty home page section list (AC-FAC-006.1, .2, .3, .5)."""

from __future__ import annotations

import uuid
from datetime import time
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.curriculum import Course, Program
from cbpupsis_database.models.enrollment import StudentCourseEnrollment, TermEnrollment
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.sections import CourseSection, SectionSchedule
from cbpupsis_shared.domains.iam import service as iam_service
from tests.domains.sections.test_sections import _faculty, _session, _student, _term

LIST = "/api/v1/faculty/sections"
MINE = "2021-00601-MN-0"
OTHER = "2021-00602-MN-0"


@pytest.fixture
async def home(db: AsyncSession, grant):
    """Faculty A teaches two sections now and one last term; B teaches one now."""
    mine = await _faculty(db, MINE, "fac006.a@pup.edu.ph")
    other = await _faculty(db, OTHER, "fac006.b@pup.edu.ph")
    await grant(mine.id, "ReadCourseSection")
    group = await db.scalar(
        select(Group).where(Group.name == "group-ReadCourseSection")
    )
    await iam_service.add_user_to_group(db, other.id, group.id)
    program = Program(
        code="BSCS",
        name="Bachelor of Science in Computer Science",
        department="Computer Science",
        college="CCIS",
        total_units_required=Decimal("150.0"),
    )
    current = _term(current=True, year="2026-2027")
    prior = _term(current=False, year="2025-2026")
    algo = Course(
        course_code="COMP 301",
        title="Algorithms",
        lecture_units=Decimal("3.0"),
        lab_units=Decimal("0.0"),
        is_nstp=False,
    )
    db.add_all([program, current, prior, algo])
    await db.flush()

    def section(faculty_id, term_id, name):
        return CourseSection(
            academic_term_id=term_id,
            course_id=algo.id,
            faculty_id=faculty_id,
            section_name=name,
            capacity=40,
        )

    own = section(mine.id, current.id, "BSCS 3-1")
    own_empty = section(mine.id, current.id, "BSCS 3-2")
    own_prior = section(mine.id, prior.id, "BSCS 2-1")
    foreign = section(other.id, current.id, "BSCS 3-3")
    db.add_all([own, own_empty, own_prior, foreign])
    await db.flush()
    db.add_all(
        [
            SectionSchedule(
                section_id=own.id,
                day_of_week=0,
                start_time=time(7, 30),
                end_time=time(9, 0),
                room="S501",
            ),
            SectionSchedule(
                section_id=own.id,
                day_of_week=3,
                start_time=time(7, 30),
                end_time=time(9, 0),
                room=None,
            ),
        ]
    )
    # Two enrolled students and one who dropped, all in the own section.
    for n, status in enumerate(("enrolled", "enrolled", "dropped")):
        student = await _student(
            db,
            program_id=program.id,
            number=f"2023-0060{n}-MN-0",
            name=f"Student {n}",
            email=f"fac006.s{n}@pup.edu.ph",
        )
        await db.flush()
        enrollment = TermEnrollment(student_id=student.id, academic_term_id=current.id)
        db.add(enrollment)
        await db.flush()
        db.add(
            StudentCourseEnrollment(
                term_enrollment_id=enrollment.id,
                academic_term_id=current.id,
                section_id=own.id,
                status=status,
            )
        )
    await db.commit()
    return {
        "current": current,
        "prior": prior,
        "own": own,
        "own_empty": own_empty,
        "own_prior": own_prior,
        "foreign": foreign,
    }


async def test_ac_fac_006_1_rows_carry_course_schedule_and_counts(
    client: AsyncClient, home
) -> None:
    """No termId: the current term's sections, with every home page field."""
    headers = await _session(client, MINE)
    response = await client.get(LIST, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    row = next(item for item in body["items"] if item["id"] == str(home["own"].id))
    assert row == {
        "id": str(home["own"].id),
        "courseCode": "COMP 301",
        "courseTitle": "Algorithms",
        "sectionName": "BSCS 3-1",
        "section_name": "BSCS 3-1",
        "termId": str(home["current"].id),
        "meetings": [
            {"day": 0, "start": "07:30:00", "end": "09:00:00", "room": "S501"},
            {"day": 3, "start": "07:30:00", "end": "09:00:00", "room": None},
        ],
        "capacity": 40,
        "enrolledCount": 2,
        "status": "open",
    }


async def test_ac_fac_006_1_enrolled_count_excludes_dropped(
    client: AsyncClient, home
) -> None:
    """Three rows on the section, one dropped: enrolledCount is 2, not 3."""
    headers = await _session(client, MINE)
    items = (await client.get(LIST, headers=headers)).json()["items"]
    counts = {item["id"]: item["enrolledCount"] for item in items}
    assert counts[str(home["own"].id)] == 2
    assert counts[str(home["own_empty"].id)] == 0


async def test_ac_fac_006_2_term_id_picks_that_term(client: AsyncClient, home) -> None:
    headers = await _session(client, MINE)
    response = await client.get(
        LIST, params={"termId": str(home["prior"].id)}, headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [str(home["own_prior"].id)]
    assert body["items"][0]["termId"] == str(home["prior"].id)


async def test_ac_fac_006_2_unknown_term_is_404(client: AsyncClient, home) -> None:
    headers = await _session(client, MINE)
    response = await client.get(
        LIST, params={"termId": str(uuid.uuid4())}, headers=headers
    )
    assert response.status_code == 404
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_fac_006_3_no_sections_in_term_is_empty_page(
    client: AsyncClient, home
) -> None:
    """Faculty B teaches nothing last term: 200 with empty items and total 0."""
    headers = await _session(client, OTHER)
    response = await client.get(
        LIST, params={"termId": str(home["prior"].id)}, headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["items"] == [] and body["total"] == 0


async def test_ac_fac_006_5_list_never_holds_another_faculty_section(
    client: AsyncClient, home
) -> None:
    for employee_id, expected in (
        (MINE, {str(home["own"].id), str(home["own_empty"].id)}),
        (OTHER, {str(home["foreign"].id)}),
    ):
        headers = await _session(client, employee_id)
        items = (await client.get(LIST, headers=headers)).json()["items"]
        assert {item["id"] for item in items} == expected
