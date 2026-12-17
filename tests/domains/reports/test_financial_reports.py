"""Acceptance tests for US-RPT-003 (#201 / #202): collection and revenue reports.

Finance sees collections for a term and revenue over a term range, by program
and fee type, with CSV and PDF exports. Registrar, Dean, Chair, and students are
refused. No response holds a student's name, number, email, or id.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.billing import StudentBillingAccount
from cbpupsis_database.models.curriculum import Program
from cbpupsis_database.models.iam import (
    Group,
    Permission,
    Policy,
    PolicyPermission,
    UserGroup,
    UserPolicy,
)
from cbpupsis_database.models.users import (
    AdminPosition,
    AdminProfile,
    StudentProfile,
    User,
)
from cbpupsis_shared.domains.auth.constants import ROLE_ADMIN, ROLE_STUDENT
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.auth.service.tokens import issue_role_session
from cbpupsis_shared.domains.billing.client import (
    AssessmentCourse,
    AssessmentInputs,
    StoredAssessment,
    calculate_assessment,
)
from cbpupsis_shared.domains.billing.reporting import split_collected
from cbpupsis_shared.domains.iam.constants import ADMIN_GROUP, ADMIN_POSITION_POLICIES
from cbpupsis_shared.domains.reports.constants import READ_FINANCIAL_REPORT

BASE = "/api/v1/admin/reports"
COLLECTIONS_URL = f"{BASE}/collections"
REVENUE_URL = f"{BASE}/revenue"
PASSWORD = "ReportPassword123!"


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
    """An MFA-complete admin session, granted ReadFinancialReport when ``grant``."""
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
            select(Permission).where(Permission.action == READ_FINANCIAL_REPORT)
        )
        policy = await db.scalar(
            select(Policy).where(Policy.name == "FinancialReportReader")
        )
        if perm is None:
            perm = Permission(action=READ_FINANCIAL_REPORT, description="test")
            policy = Policy(name="FinancialReportReader")
            db.add_all([perm, policy])
            await db.flush()
            db.add(PolicyPermission(policy_id=policy.id, permission_id=perm.id))
        db.add(UserPolicy(user_id=user.id, policy_id=policy.id))
    await db.commit()
    pair = await issue_role_session(
        db, user.id, role=ROLE_ADMIN, ip_address="127.0.0.1", mfa=True
    )
    return {"Authorization": f"Bearer {pair.access_token}"}


async def _term(db: AsyncSession, year: int) -> AcademicTerm:
    term = AcademicTerm(
        academic_year=f"{year}-{year + 1}",
        semester="FIRST_SEMESTER",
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


async def _program(db: AsyncSession, code: str) -> Program:
    program = Program(
        code=code,
        name=f"Program {code}",
        department="Department of Accountancy",
        college="College of Accountancy and Finance",
        total_units_required=Decimal("140.0"),
        is_active=True,
    )
    db.add(program)
    await db.flush()
    return program


class _Students:
    """Students with a stored assessment and an amount paid."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.serial = 0
        self.identities: list[str] = []

    async def assessed(
        self,
        term: AcademicTerm,
        program: Program,
        *,
        paid: str,
        fhe: bool = False,
        tuition_per_unit: str = "200.00",
        registration: str = "100.00",
        lab: str = "150.00",
        misc: str = "200.00",
        units: str = "15",
    ) -> uuid.UUID:
        self.serial += 1
        user = User(
            email=f"payer{self.serial}-{uuid.uuid4().hex[:6]}@example.com",
            full_name=f"Paying Student {self.serial}",
            password_hash=hash_password(PASSWORD),
            is_active=True,
            email_verified_at=datetime.now(UTC),
        )
        self.db.add(user)
        await self.db.flush()
        number = f"2026-{self.serial + 70000:05d}-MN-0"
        self.db.add(
            StudentProfile(
                user_id=user.id,
                student_number=number,
                program_id=program.id,
                year_level=1,
                fhe_qualified=fhe,
            )
        )
        inputs = AssessmentInputs(
            student_id=user.id,
            term_id=term.id,
            program_id=program.id,
            fee_structure_id=uuid.uuid4(),
            courses=[AssessmentCourse(section_id=uuid.uuid4(), units=Decimal(units))],
            tuition_per_unit=Decimal(tuition_per_unit),
            registration_fee=Decimal(registration),
            lab_fee=Decimal(lab),
            misc_fee=Decimal(misc),
            fhe_qualified=fhe,
            fhe_forfeited=False,
            fhe_forfeiture_reason=None,
        )
        stored = StoredAssessment(
            inputs=inputs, assessment=calculate_assessment(inputs)
        )
        self.db.add(
            StudentBillingAccount(
                student_id=user.id,
                academic_term_id=term.id,
                gross_amount=Decimal(stored.assessment.amountAssessed),
                fhe_subsidy_amount=Decimal(stored.assessment.subsidyApplied),
                amount_paid=Decimal(paid),
                assessment_snapshot=stored.model_dump(mode="json"),
                due_date=date(2026, 9, 1),
            )
        )
        await self.db.flush()
        self.identities += [str(user.id), number, user.email, user.full_name]
        return user.id


def _program_row(body: dict, code: str) -> dict | None:
    return next((p for p in body["programs"] if p["programCode"] == code), None)


def _revenue(body: dict) -> dict[tuple[str, str], dict[str, str]]:
    found: dict[tuple[str, str], dict[str, str]] = {}
    for row in body["rows"]:
        key = (row["termId"], row["programCode"])
        found.setdefault(key, {})[row["feeType"]] = row["collected"]
    return found


def _csv(response) -> list[list[str]]:
    return list(csv.reader(io.StringIO(response.content.decode("utf-8"))))


def _pdf_text(response) -> str:
    reader = PdfReader(io.BytesIO(response.content))
    return " ".join(
        " ".join((page.extract_text() or "").split()) for page in reader.pages
    )


# --------------------------------------------------------------------------- #
# AC-RPT-003.1: collections                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_003_1_collections_by_program_with_fhe_covered_student(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    a, b = await _program(db, "BSA"), await _program(db, "BSMA")
    seed = _Students(db)
    await seed.assessed(term, a, paid="1000.00")
    await seed.assessed(term, a, paid="3450.00")
    await seed.assessed(term, b, paid="0.00", fhe=True)
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    res = await client.get(
        COLLECTIONS_URL, params={"termId": str(term.id)}, headers=headers
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["termId"] == str(term.id)
    assert _program_row(body, "BSA") == {
        "programId": str(a.id),
        "programCode": "BSA",
        "programName": "Program BSA",
        "assessed": "6900.00",
        "fheCovered": "0.00",
        "collected": "4450.00",
        "outstanding": "2450.00",
        "collectionRate": "64.49",
    }
    fhe_row = _program_row(body, "BSMA")
    # The fully FHE-covered student's tuition is in fheCovered; they owe nothing.
    assert fhe_row["assessed"] == "3450.00"
    assert fhe_row["fheCovered"] == "3450.00"
    assert fhe_row["collected"] == "0.00"
    assert fhe_row["outstanding"] == "0.00"
    assert fhe_row["collectionRate"] is None
    assert body["overall"]["assessed"] == "10350.00"
    assert body["overall"]["outstanding"] == "2450.00"


@pytest.mark.asyncio
async def test_ac_rpt_003_1_another_terms_records_are_not_counted(
    client: AsyncClient, db: AsyncSession
) -> None:
    r1, r2 = await _term(db, 2026), await _term(db, 2027)
    a, c = await _program(db, "BSA"), await _program(db, "BSBA")
    seed = _Students(db)
    await seed.assessed(r1, a, paid="500.00")
    await seed.assessed(r2, c, paid="3450.00")
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    one = (
        await client.get(
            COLLECTIONS_URL, params={"termId": str(r1.id)}, headers=headers
        )
    ).json()
    two = (
        await client.get(
            COLLECTIONS_URL, params={"termId": str(r2.id)}, headers=headers
        )
    ).json()

    assert [p["programCode"] for p in one["programs"]] == ["BSA"]
    assert _program_row(one, "BSA")["collected"] == "500.00"
    assert _program_row(one, "BSA")["outstanding"] == "2950.00"
    assert [p["programCode"] for p in two["programs"]] == ["BSBA"]
    assert _program_row(two, "BSBA")["outstanding"] == "0.00"


@pytest.mark.asyncio
async def test_ac_rpt_003_1_centavo_amounts_stay_exact(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    a = await _program(db, "BSA")
    await _Students(db).assessed(
        term,
        a,
        paid="0.01",
        tuition_per_unit="199.99",
        registration="100.05",
        lab="150.05",
        misc="200.05",
    )
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    row = _program_row(
        (
            await client.get(
                COLLECTIONS_URL, params={"termId": str(term.id)}, headers=headers
            )
        ).json(),
        "BSA",
    )

    assert row["assessed"] == "3450.00"
    assert row["fheCovered"] == "0.00"
    assert row["collected"] == "0.01"
    assert row["outstanding"] == "3449.99"
    assert row["collectionRate"] == "0.00"


# --------------------------------------------------------------------------- #
# AC-RPT-003.2: revenue                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_003_2_revenue_per_term_and_program_split_by_fee_type(
    client: AsyncClient, db: AsyncSession
) -> None:
    r1, r2 = await _term(db, 2026), await _term(db, 2027)
    a = await _program(db, "BSA")
    seed = _Students(db)
    await seed.assessed(r1, a, paid="3450.00")
    await seed.assessed(
        r2,
        a,
        paid="500.00",
        tuition_per_unit="20.00",
        registration="50.00",
        lab="50.00",
        misc="100.00",
    )
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    res = await client.get(
        REVENUE_URL,
        params={"fromTermId": str(r1.id), "toTermId": str(r2.id)},
        headers=headers,
    )

    assert res.status_code == 200, res.text
    body = res.json()
    split = _revenue(body)
    assert split[(str(r1.id), "BSA")] == {
        "TUITION": "3000.00",
        "REGISTRATION": "100.00",
        "LAB": "150.00",
        "MISC": "200.00",
    }
    assert split[(str(r2.id), "BSA")] == {
        "TUITION": "300.00",
        "REGISTRATION": "50.00",
        "LAB": "50.00",
        "MISC": "100.00",
    }
    assert body["collected"] == "3950.00"
    assert body["rows"][0]["termId"] == str(r1.id)


@pytest.mark.asyncio
async def test_ac_rpt_003_2_one_term_range_holds_only_that_term(
    client: AsyncClient, db: AsyncSession
) -> None:
    r1, r2, r3 = await _term(db, 2026), await _term(db, 2027), await _term(db, 2028)
    a = await _program(db, "BSA")
    seed = _Students(db)
    for term in (r1, r2, r3):
        await seed.assessed(term, a, paid="3450.00")
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    body = (
        await client.get(
            REVENUE_URL,
            params={"fromTermId": str(r2.id), "toTermId": str(r2.id)},
            headers=headers,
        )
    ).json()

    assert {row["termId"] for row in body["rows"]} == {str(r2.id)}


def test_ac_rpt_003_2_partial_payment_split_sums_to_collected() -> None:
    lines = {
        "TUITION": Decimal("3000.00"),
        "REGISTRATION": Decimal("100.00"),
        "LAB": Decimal("150.00"),
        "MISC": Decimal("200.00"),
    }
    for paid in ("0.01", "1000.00", "3449.99", "3450.00", "3500.00"):
        split = split_collected(Decimal(paid), lines)
        assert sum(split.values()) == Decimal(paid)
        assert all(split[code] <= lines[code] for code in lines)
    assert split_collected(Decimal("3500.00"), lines)["OTHER"] == Decimal("50.00")


@pytest.mark.asyncio
async def test_ac_rpt_003_2_from_term_after_to_term_is_invalid_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    r1, r2 = await _term(db, 2026), await _term(db, 2027)
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    for url in (REVENUE_URL, f"{REVENUE_URL}/export"):
        res = await client.get(
            url,
            params={"fromTermId": str(r2.id), "toTermId": str(r1.id)},
            headers=headers,
        )
        assert res.status_code == 400, res.text
        assert res.json()["code"] == "INVALID_INPUT"


# --------------------------------------------------------------------------- #
# AC-RPT-003.3: exports hold exactly the numbers on screen                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_003_3_collections_exports_match_the_report(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    a, b = await _program(db, "BSA"), await _program(db, "BSMA")
    seed = _Students(db)
    await seed.assessed(term, a, paid="1000.00")
    await seed.assessed(term, a, paid="0.01", tuition_per_unit="199.99")
    await seed.assessed(term, b, paid="0.00", fhe=True)
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)
    params = {"termId": str(term.id)}

    report = (await client.get(COLLECTIONS_URL, params=params, headers=headers)).json()
    csv_res = await client.get(
        f"{COLLECTIONS_URL}/export", params={**params, "format": "csv"}, headers=headers
    )
    pdf_res = await client.get(
        f"{COLLECTIONS_URL}/export", params={**params, "format": "pdf"}, headers=headers
    )

    assert csv_res.status_code == 200
    assert csv_res.headers["content-type"].startswith("text/csv")
    lines = _csv(csv_res)
    head = lines[0]
    figures = ["assessed", "fheCovered", "collected", "outstanding", "collectionRate"]
    assert head == ["programId", "programCode", "programName", *figures]
    by_code = {line[1]: dict(zip(head, line, strict=True)) for line in lines[1:]}
    for program in report["programs"]:
        line = by_code[program["programCode"]]
        for name in figures:
            assert line[name] == (program[name] or "")
    for name in figures:
        assert by_code["TOTAL"][name] == (report["overall"][name] or "")

    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    text = _pdf_text(pdf_res)
    for program in report["programs"]:
        assert program["programCode"] in text
        for name in ("assessed", "fheCovered", "collected", "outstanding"):
            assert program[name] in text


@pytest.mark.asyncio
async def test_ac_rpt_003_3_revenue_exports_match_the_report(
    client: AsyncClient, db: AsyncSession
) -> None:
    r1, r2 = await _term(db, 2026), await _term(db, 2027)
    a = await _program(db, "BSA")
    seed = _Students(db)
    await seed.assessed(r1, a, paid="3450.00")
    await seed.assessed(r2, a, paid="1234.56")
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)
    params = {"fromTermId": str(r1.id), "toTermId": str(r2.id)}

    report = (await client.get(REVENUE_URL, params=params, headers=headers)).json()
    csv_res = await client.get(
        f"{REVENUE_URL}/export", params={**params, "format": "csv"}, headers=headers
    )
    pdf_res = await client.get(
        f"{REVENUE_URL}/export", params={**params, "format": "pdf"}, headers=headers
    )

    lines = _csv(csv_res)
    head = lines[0]
    assert head == [
        "termId",
        "term",
        "programId",
        "programCode",
        "programName",
        "feeType",
        "collected",
    ]
    data = [dict(zip(head, line, strict=True)) for line in lines[1:]]
    assert [(d["termId"], d["feeType"], d["collected"]) for d in data[:-1]] == [
        (r["termId"], r["feeType"], r["collected"]) for r in report["rows"]
    ]
    assert data[-1]["collected"] == report["collected"] == "4684.56"
    assert pdf_res.status_code == 200 and pdf_res.content.startswith(b"%PDF")
    assert "4684.56" in _pdf_text(pdf_res)


@pytest.mark.asyncio
async def test_ac_rpt_003_3_unknown_export_format_is_invalid_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    res = await client.get(
        f"{COLLECTIONS_URL}/export",
        params={"termId": str(term.id), "format": "xls"},
        headers=headers,
    )

    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_INPUT"


# --------------------------------------------------------------------------- #
# AC-RPT-003.4: Finance only                                                  #
# --------------------------------------------------------------------------- #


def _routes(r1: AcademicTerm) -> list[tuple[str, dict[str, str]]]:
    one = str(r1.id)
    return [
        (COLLECTIONS_URL, {"termId": one}),
        (f"{COLLECTIONS_URL}/export", {"termId": one, "format": "csv"}),
        (REVENUE_URL, {"fromTermId": one, "toTermId": one}),
        (
            f"{REVENUE_URL}/export",
            {"fromTermId": one, "toTermId": one, "format": "pdf"},
        ),
    ]


@pytest.mark.asyncio
async def test_ac_rpt_003_4_finance_generates_and_exports_both_reports(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    await _Students(db).assessed(term, await _program(db, "BSA"), paid="3450.00")
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    for url, params in _routes(term):
        res = await client.get(url, params=params, headers=headers)
        assert res.status_code == 200, (url, res.text)


@pytest.mark.asyncio
async def test_ac_rpt_003_4_registrar_dean_and_chair_are_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    await db.commit()
    sessions = [
        await _admin(db, AdminPosition.registrar, grant=False),
        await _admin(db, AdminPosition.dean, college="CAF", grant=False),
        await _admin(
            db, AdminPosition.chairperson, department="DA", college="CAF", grant=False
        ),
        # A stray grant still does not open the Financial tab to them.
        await _admin(db, AdminPosition.registrar, grant=True),
    ]

    for headers in sessions:
        for url, params in _routes(term):
            res = await client.get(url, params=params, headers=headers)
            assert res.status_code == 403, (url, res.text)
            assert res.json()["code"] == "AUTH_INSUFFICIENT_ROLE"


@pytest.mark.asyncio
async def test_ac_rpt_003_4_student_session_is_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    student_id = await _Students(db).assessed(
        term, await _program(db, "BSA"), paid="0.00"
    )
    await db.commit()
    pair = await issue_role_session(
        db, student_id, role=ROLE_STUDENT, ip_address="127.0.0.1", mfa=True
    )
    headers = {"Authorization": f"Bearer {pair.access_token}"}

    for url, params in _routes(term):
        res = await client.get(url, params=params, headers=headers)
        assert res.status_code == 403, (url, res.text)


def test_ac_rpt_003_4_report_grant_goes_to_finance_only() -> None:
    assert "FinancialReportReader" in ADMIN_POSITION_POLICIES["finance"]
    for position in ("chairperson", "dean", "registrar"):
        assert "FinancialReportReader" not in ADMIN_POSITION_POLICIES[position]


# --------------------------------------------------------------------------- #
# AC-RPT-003.5: totals only                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_003_5_reports_and_exports_hold_no_student_identity(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    a = await _program(db, "BSA")
    seed = _Students(db)
    # One program with a single student: its totals are that student's figures.
    await seed.assessed(term, a, paid="3450.00")
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)

    responses = [
        await client.get(url, params=params, headers=headers)
        for url, params in _routes(term)
    ]
    report = responses[0].json()
    assert _program_row(report, "BSA")["assessed"] == "3450.00"
    texts = [r.text for r in responses[:3]] + [_pdf_text(responses[3])]
    for text in texts:
        for value in seed.identities:
            assert value.lower() not in text.lower()
        assert "studentId" not in text and "studentNumber" not in text


# --------------------------------------------------------------------------- #
# Responses table                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ac_rpt_003_responses_unknown_or_malformed_terms(
    client: AsyncClient, db: AsyncSession
) -> None:
    term = await _term(db, 2026)
    await db.commit()
    headers = await _admin(db, AdminPosition.finance)
    unknown = str(uuid.uuid4())

    missing = await client.get(
        COLLECTIONS_URL, params={"termId": unknown}, headers=headers
    )
    missing_range = await client.get(
        REVENUE_URL,
        params={"fromTermId": str(term.id), "toTermId": unknown},
        headers=headers,
    )
    malformed = await client.get(
        COLLECTIONS_URL, params={"termId": "nope"}, headers=headers
    )
    absent = await client.get(REVENUE_URL, params={}, headers=headers)

    assert missing.status_code == 404
    assert missing.json()["code"] == "RESOURCE_NOT_FOUND"
    assert missing_range.status_code == 404
    assert malformed.status_code == 400
    assert malformed.json()["code"] == "INVALID_INPUT"
    assert absent.status_code == 400
