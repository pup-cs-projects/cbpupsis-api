"""US-ACAD-003: store, check, and serve the academic calendar (AC-ACAD-003.1 to .10)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.exceptions import AppError
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.enrollment import TermEnrollment
from cbpupsis_database.models.users import User
from cbpupsis_shared.domains.academic_calendar import client as calendar_client
from cbpupsis_shared.domains.academic_calendar.constants import (
    MANAGE_ACADEMIC_CALENDAR,
    MANILA,
    PERIOD_EXTENDED_ACTION,
    TERM_CREATED_ACTION,
    TERM_UPDATED_ACTION,
    EnrollmentPeriodType,
)
from cbpupsis_shared.domains.academic_calendar.exceptions import (
    CalendarDatesOutOfOrderError,
)
from cbpupsis_shared.domains.academic_calendar.service import (
    CalendarDates,
    check_order,
)
from cbpupsis_shared.domains.academics import client as academics_client
from cbpupsis_shared.domains.enrollment import service as enrollment_service
from cbpupsis_shared.domains.enrollment.exceptions import AddDropPeriodClosedError
from cbpupsis_shared.domains.enrollment.schemas import (
    AddDropRequestCreate,
    DropSectionItem,
)
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    ADMIN_POSITION_POLICIES,
    CHAIR_GROUP,
    DEAN_GROUP,
    REGISTRAR_GROUP,
)
from scripts.seed_iam import seed as seed_iam
from tests.domains.academic_standing.test_academic_standing import (
    _make_admin,
    _student_headers,
)

PUBLIC = "/api/v1/academic-calendar/terms"
ADMIN = "/api/v1/admin/academic-calendar/terms"
TODAY = datetime.now(MANILA).date()


def _d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _term_body(**overrides) -> dict:
    """A valid calendar around today: EARLY has ended, REGULAR is open."""
    body = {
        "academicYear": "2026-2027",
        "semester": "FIRST",
        "isCurrent": True,
        "termStart": _d(-60),
        "termEnd": _d(70),
        "finalExamsStart": _d(60),
        "enrollmentPeriods": [
            {"type": "EARLY", "start": _d(-50), "end": _d(-40)},
            {"type": "REGULAR", "start": _d(-30), "end": _d(10)},
            {"type": "LATE", "start": _d(11), "end": _d(15)},
        ],
        "addDropDeadline": _d(20),
        "gradeSubmissionDeadline": _d(80),
        "holidays": [{"name": "All Saints' Day", "start": _d(5), "end": None}],
    }
    body.update(overrides)
    return body


@pytest.fixture
async def people(db: AsyncSession):
    await seed_iam(db)
    _, registrar = await _make_admin(
        db,
        email="registrar@pup.edu.ph",
        position="registrar",
        department=None,
        college=None,
    )
    _, dean = await _make_admin(
        db, email="dean@pup.edu.ph", position="dean", department=None, college="CCIS"
    )
    _, chair = await _make_admin(
        db,
        email="chair@pup.edu.ph",
        position="chairperson",
        department="Computer Science",
        college="CCIS",
    )
    student = User(
        email="student@iskolarngbayan.pup.edu.ph", password_hash="!x", is_active=True
    )
    db.add(student)
    await db.commit()
    return {
        "registrar": registrar,
        "dean": dean,
        "chair": chair,
        "student": await _student_headers(db, student),
        "student_id": student.id,
    }


async def _create(client: AsyncClient, people, **overrides) -> dict:
    response = await client.post(
        ADMIN, json=_term_body(**overrides), headers=people["registrar"]
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _audit_rows(db: AsyncSession, term_id: str) -> list[AuditEntry]:
    return list(
        await db.scalars(
            select(AuditEntry)
            .where(AuditEntry.target_id == term_id)
            .order_by(AuditEntry.occurred_at)
        )
    )


# --- AC-ACAD-003.1 and .7: saving ------------------------------------------


async def test_ac_acad_003_1_registrar_saves_the_whole_calendar(
    client: AsyncClient, people
) -> None:
    body = await _create(client, people)
    assert body["academicYear"] == "2026-2027" and body["isCurrent"] is True
    assert body["termStart"] == _d(-60) and body["termEnd"] == _d(70)
    assert body["finalExamsStart"] == _d(60)
    assert [p["type"] for p in body["enrollmentPeriods"]] == [
        "EARLY",
        "REGULAR",
        "LATE",
    ]
    regular = body["enrollmentPeriods"][1]
    assert regular["isOpen"] is True and regular["end"] == _d(10)
    assert body["addDropDeadline"] == _d(20)
    assert body["gradeSubmissionDeadline"] == _d(80)
    assert body["holidays"] == [
        {"name": "All Saints' Day", "start": _d(5), "end": None}
    ]


async def test_ac_acad_003_7_end_dates_are_stored_through_235959_manila(
    client: AsyncClient, db: AsyncSession, people
) -> None:
    body = await _create(client, people)
    regular = body["enrollmentPeriods"][1]
    ends_at = datetime.fromisoformat(regular["endsAt"].replace("Z", "+00:00"))
    assert ends_at.astimezone(MANILA).time().isoformat() == "23:59:59"
    starts_at = datetime.fromisoformat(regular["startsAt"].replace("Z", "+00:00"))
    assert starts_at.astimezone(MANILA).time().isoformat() == "00:00:00"
    term = await db.get(AcademicTerm, uuid.UUID(body["termId"]))
    stored = term.regular_enrollment_end
    stored = stored if stored.tzinfo else stored.replace(tzinfo=UTC)
    assert stored == ends_at


def test_ac_acad_003_7_boundary_235959_open_and_next_midnight_closed() -> None:
    end = date(2026, 8, 15)
    window = (
        calendar_client.opens_at(date(2026, 8, 1)),
        calendar_client.closes_at(end),
    )
    last_second = datetime(2026, 8, 15, 23, 59, 59, tzinfo=MANILA)
    next_midnight = datetime(2026, 8, 16, 0, 0, 0, tzinfo=MANILA)
    assert calendar_client.is_open(window, last_second) is True
    assert calendar_client.is_open(window, next_midnight) is False
    first_second = datetime(2026, 8, 1, 0, 0, 0, tzinfo=MANILA)
    assert calendar_client.is_open(window, first_second) is True


# --- AC-ACAD-003.2 to .4: the order check ----------------------------------


def _dates(**overrides) -> CalendarDates:
    values = {
        "term_start": date(2026, 8, 1),
        "term_end": date(2026, 12, 20),
        "final_exams_start": date(2026, 12, 10),
        "periods": {
            EnrollmentPeriodType.EARLY: (date(2026, 8, 1), date(2026, 8, 5)),
            EnrollmentPeriodType.REGULAR: (date(2026, 8, 6), date(2026, 8, 15)),
            EnrollmentPeriodType.LATE: (date(2026, 8, 16), date(2026, 8, 20)),
        },
        "add_drop_deadline": date(2026, 8, 25),
        "grade_submission_deadline": date(2026, 12, 30),
    }
    values.update(overrides)
    return CalendarDates(**values)


def test_ac_acad_003_7_dates_in_order_pass() -> None:
    check_order(_dates())
    # Equal dates keep the order: finals can start on the last enrollment day.
    check_order(_dates(add_drop_deadline=date(2026, 8, 20)))


@pytest.mark.parametrize(
    ("overrides", "fields"),
    [
        (
            {"term_start": date(2026, 8, 2)},
            ["termStart", "enrollmentPeriods.EARLY.start"],
        ),
        (
            {
                "periods": {
                    EnrollmentPeriodType.REGULAR: (date(2026, 8, 15), date(2026, 8, 6))
                }
            },
            ["enrollmentPeriods.REGULAR.start", "enrollmentPeriods.REGULAR.end"],
        ),
        (
            {"final_exams_start": date(2026, 8, 19)},
            ["enrollmentPeriods.LATE.end", "finalExamsStart"],
        ),
        (
            {"term_end": date(2026, 12, 9), "grade_submission_deadline": None},
            ["finalExamsStart", "termEnd"],
        ),
    ],
    ids=[
        "term-start-after-enrollment-start",
        "enrollment-end-before-start",
        "final-exams-before-enrollment-end",
        "term-end-before-final-exams",
    ],
)
def test_ac_acad_003_2_order_check_names_each_pair(overrides, fields) -> None:
    with pytest.raises(CalendarDatesOutOfOrderError) as raised:
        check_order(_dates(**overrides))
    assert raised.value.response_fields == {"details": {"fields": fields}}


async def test_ac_acad_003_2_out_of_order_save_is_refused_naming_both(
    client: AsyncClient, people
) -> None:
    response = await client.post(
        ADMIN, json=_term_body(finalExamsStart=_d(12)), headers=people["registrar"]
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "CALENDAR_DATES_OUT_OF_ORDER"
    assert body["details"]["fields"] == [
        "enrollmentPeriods.LATE.end",
        "finalExamsStart",
    ]


async def test_ac_acad_003_3_overlapping_periods_are_refused(
    client: AsyncClient, people
) -> None:
    periods = [
        {"type": "EARLY", "start": _d(-50), "end": _d(-30)},
        {"type": "REGULAR", "start": _d(-30), "end": _d(10)},
    ]
    response = await client.post(
        ADMIN, json=_term_body(enrollmentPeriods=periods), headers=people["registrar"]
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "CALENDAR_DATES_OUT_OF_ORDER"
    assert body["details"]["fields"] == [
        "enrollmentPeriods.EARLY.end",
        "enrollmentPeriods.REGULAR.start",
    ]


async def test_ac_acad_003_4_add_drop_before_enrollment_closes_is_refused(
    client: AsyncClient, people
) -> None:
    response = await client.post(
        ADMIN, json=_term_body(addDropDeadline=_d(14)), headers=people["registrar"]
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "CALENDAR_DATES_OUT_OF_ORDER"
    assert response.json()["details"]["fields"] == [
        "enrollmentPeriods.LATE.end",
        "addDropDeadline",
    ]


async def test_ac_acad_003_4_grade_deadline_before_term_end_is_refused(
    client: AsyncClient, people
) -> None:
    response = await client.post(
        ADMIN,
        json=_term_body(gradeSubmissionDeadline=_d(69)),
        headers=people["registrar"],
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "CALENDAR_DATES_OUT_OF_ORDER"
    assert response.json()["details"]["fields"] == [
        "termEnd",
        "gradeSubmissionDeadline",
    ]


# --- AC-ACAD-003.5 and .6: changing a period -------------------------------


async def test_ac_acad_003_5_ended_period_cannot_be_rewritten(
    client: AsyncClient, people
) -> None:
    term = await _create(client, people)
    periods = _term_body()["enrollmentPeriods"]
    periods[0] = {"type": "EARLY", "start": _d(-50), "end": _d(-39)}
    response = await client.put(
        f"{ADMIN}/{term['termId']}",
        json=_term_body(enrollmentPeriods=periods),
        headers=people["registrar"],
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "CALENDAR_PERIOD_CLOSED"
    assert response.json()["details"] == {"period": "EARLY"}

    # An open or future period can still change.
    periods = _term_body()["enrollmentPeriods"]
    periods[2] = {"type": "LATE", "start": _d(11), "end": _d(17)}
    response = await client.put(
        f"{ADMIN}/{term['termId']}",
        json=_term_body(enrollmentPeriods=periods),
        headers=people["registrar"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["enrollmentPeriods"][2]["end"] == _d(17)


async def test_ac_acad_003_5_extending_an_ended_period_is_refused(
    client: AsyncClient, people
) -> None:
    term = await _create(client, people)
    response = await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "EARLY", "newEnd": _d(-35), "reason": "Typhoon"},
        headers=people["registrar"],
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "CALENDAR_PERIOD_CLOSED"


async def test_ac_acad_003_6_extension_applies_at_once_and_keeps_reason(
    client: AsyncClient, db: AsyncSession, people
) -> None:
    term = await _create(client, people)
    response = await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "LATE", "newEnd": _d(18), "reason": "Typhoon Kristine"},
        headers=people["registrar"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["enrollmentPeriods"][2]["end"] == _d(18)
    read = await client.get(PUBLIC, headers=people["student"])
    assert read.json()["current"]["enrollmentPeriods"][2]["end"] == _d(18)
    [*_, extension] = await _audit_rows(db, term["termId"])
    assert extension.action == PERIOD_EXTENDED_ACTION
    assert extension.payload["reason"] == "Typhoon Kristine"
    assert extension.payload["period"] == "LATE"


async def test_ac_acad_003_6_extension_with_empty_reason_is_refused(
    client: AsyncClient, people
) -> None:
    term = await _create(client, people)
    response = await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "LATE", "newEnd": _d(18), "reason": "   "},
        headers=people["registrar"],
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_ac_acad_003_6_extension_that_breaks_order_is_refused(
    client: AsyncClient, people
) -> None:
    term = await _create(client, people)
    response = await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "LATE", "newEnd": _d(21), "reason": "Typhoon"},
        headers=people["registrar"],
    )
    assert response.status_code == 422, response.text
    assert response.json()["details"]["fields"] == [
        "enrollmentPeriods.LATE.end",
        "addDropDeadline",
    ]


# --- AC-ACAD-003.8: audit --------------------------------------------------


async def test_ac_acad_003_8_each_write_adds_one_audit_row(
    client: AsyncClient, db: AsyncSession, people
) -> None:
    term = await _create(client, people)
    assert [r.action for r in await _audit_rows(db, term["termId"])] == [
        TERM_CREATED_ACTION
    ]
    await client.put(
        f"{ADMIN}/{term['termId']}",
        json=_term_body(gradeSubmissionDeadline=_d(85)),
        headers=people["registrar"],
    )
    await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "ADD_DROP", "newEnd": _d(25), "reason": "Flooding"},
        headers=people["registrar"],
    )
    rows = await _audit_rows(db, term["termId"])
    assert [r.action for r in rows] == [
        TERM_CREATED_ACTION,
        TERM_UPDATED_ACTION,
        PERIOD_EXTENDED_ACTION,
    ]
    created, updated, extended = rows
    assert created.actor_id is not None and created.occurred_at is not None
    assert not created.prior_state
    assert updated.prior_state["gradeSubmissionDeadline"] == _d(80)
    assert updated.new_state["gradeSubmissionDeadline"] == _d(85)
    assert extended.prior_state["addDropDeadline"] == _d(20)
    assert extended.new_state["addDropDeadline"] == _d(25)


# --- AC-ACAD-003.9 and .10: access ------------------------------------------


async def test_ac_acad_003_9_any_signed_in_user_reads_current_and_next(
    client: AsyncClient, people
) -> None:
    current = await _create(client, people)
    following = await _create(
        client,
        people,
        semester="SECOND",
        isCurrent=False,
        termStart=_d(100),
        termEnd=_d(220),
        finalExamsStart=_d(210),
        enrollmentPeriods=[{"type": "REGULAR", "start": _d(100), "end": _d(110)}],
        addDropDeadline=_d(120),
        gradeSubmissionDeadline=_d(230),
        holidays=[],
    )
    for role in ("student", "dean", "chair", "registrar"):
        response = await client.get(PUBLIC, headers=people[role])
        assert response.status_code == 200, (role, response.text)
        body = response.json()
        assert body["current"]["termId"] == current["termId"]
        assert body["next"]["termId"] == following["termId"]
        assert body["current"]["holidays"][0]["name"] == "All Saints' Day"


async def test_ac_acad_003_9_reading_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get(PUBLIC)).status_code == 401


async def test_ac_acad_003_9_student_is_refused_on_every_admin_route(
    client: AsyncClient, people
) -> None:
    term = await _create(client, people)
    headers = people["student"]
    responses = [
        await client.get(ADMIN, headers=headers),
        await client.post(ADMIN, json=_term_body(semester="X"), headers=headers),
        await client.put(
            f"{ADMIN}/{term['termId']}", json=_term_body(), headers=headers
        ),
        await client.post(
            f"{ADMIN}/{term['termId']}/extensions",
            json={"period": "LATE", "newEnd": _d(18), "reason": "x"},
            headers=headers,
        ),
    ]
    assert [r.status_code for r in responses] == [403, 403, 403, 403]


@pytest.mark.parametrize("role", ["dean", "chair"])
async def test_ac_acad_003_10_dean_and_chair_read_but_cannot_write(
    client: AsyncClient, people, role: str
) -> None:
    term = await _create(client, people)
    headers = people[role]
    assert (await client.get(PUBLIC, headers=headers)).status_code == 200
    listing = await client.get(ADMIN, headers=headers)
    assert listing.status_code == 200 and listing.json()["total"] == 1
    writes = [
        await client.post(ADMIN, json=_term_body(semester="SECOND"), headers=headers),
        await client.put(
            f"{ADMIN}/{term['termId']}", json=_term_body(), headers=headers
        ),
        await client.post(
            f"{ADMIN}/{term['termId']}/extensions",
            json={"period": "LATE", "newEnd": _d(18), "reason": "Typhoon"},
            headers=headers,
        ),
    ]
    for response in writes:
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


async def test_ac_acad_003_10_only_the_registrar_holds_the_write_permission(
    db: AsyncSession, people
) -> None:
    async def actions(group_name: str) -> set[str]:
        groups = (await iam_service.list_groups(db)).items
        group = next(g for g in groups if g.name == group_name)
        user = User(email=f"{group_name}@check.ph", password_hash="!x", is_active=True)
        db.add(user)
        await db.flush()
        await iam_service.add_user_to_group(db, user.id, group.id)
        return await iam_service.get_effective_permissions(db, user.id)

    assert MANAGE_ACADEMIC_CALENDAR in await actions(REGISTRAR_GROUP)
    assert MANAGE_ACADEMIC_CALENDAR not in await actions(DEAN_GROUP)
    assert MANAGE_ACADEMIC_CALENDAR not in await actions(CHAIR_GROUP)
    assert "AcademicCalendarAdmin" in ADMIN_POSITION_POLICIES["registrar"]
    assert "AcademicCalendarAdmin" not in ADMIN_POSITION_POLICIES["dean"]
    assert "AcademicCalendarAdmin" not in ADMIN_POSITION_POLICIES["chairperson"]


async def test_ac_acad_003_10_unknown_term_is_404(client: AsyncClient, people) -> None:
    response = await client.put(
        f"{ADMIN}/{uuid.uuid4()}", json=_term_body(), headers=people["registrar"]
    )
    assert response.status_code == 404
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


async def test_ac_acad_003_1_duplicate_term_is_409(client: AsyncClient, people) -> None:
    await _create(client, people)
    response = await client.post(ADMIN, json=_term_body(), headers=people["registrar"])
    assert response.status_code == 409
    assert response.json()["code"] == "CALENDAR_TERM_ALREADY_EXISTS"


# --- AC-ACAD-003.1: every period check reads the calendar -------------------


async def test_ac_acad_003_1_period_check_follows_a_calendar_change(
    client: AsyncClient, db: AsyncSession, people
) -> None:
    """Add and drop filing closes after the deadline, and reopens when extended."""
    term = await _create(client, people)
    term_id = uuid.UUID(term["termId"])
    db.add(
        TermEnrollment(
            student_id=people["student_id"],
            academic_term_id=term_id,
            enrollment_status="enrolled",
        )
    )
    await db.commit()
    request = AddDropRequestCreate(
        drop=[DropSectionItem(sectionId=uuid.uuid4(), reason="Conflict")]
    )
    deadline = TODAY + timedelta(days=20)
    last_second = datetime.combine(deadline, datetime.max.time(), MANILA).replace(
        microsecond=0
    )
    next_midnight = last_second + timedelta(seconds=1)

    async def window_is_closed(as_of: datetime) -> bool:
        try:
            await enrollment_service.file_add_drop_request(
                db, student_id=people["student_id"], request_data=request, as_of=as_of
            )
        except AddDropPeriodClosedError:
            return True
        except AppError:  # Any later rule means the window check passed.
            await db.rollback()
            return False
        return False

    assert await window_is_closed(last_second) is False
    assert await window_is_closed(next_midnight) is True

    response = await client.post(
        f"{ADMIN}/{term['termId']}/extensions",
        json={"period": "ADD_DROP", "newEnd": _d(25), "reason": "Typhoon"},
        headers=people["registrar"],
    )
    assert response.status_code == 200, response.text
    assert await window_is_closed(next_midnight) is False

    stored = await academics_client.get_term_by_id(db, term_id)
    window = calendar_client.add_drop_window(stored)
    assert window is not None
    assert window[1].astimezone(MANILA).date() == TODAY + timedelta(days=25)


async def test_ac_acad_003_8_rejected_writes_add_no_audit_row(
    client: AsyncClient, db: AsyncSession, people
) -> None:
    await client.post(
        ADMIN, json=_term_body(finalExamsStart=_d(12)), headers=people["registrar"]
    )
    count = await db.scalar(
        select(func.count())
        .select_from(AuditEntry)
        .where(AuditEntry.action.like("academic_calendar.%"))
    )
    assert count == 0
