"""Regression and query-shape checks for the dashboard latency fix (#338).

The 5,000-student load test (#155) found the recent activity panel scanning
``auth_audit_logs`` and the holds panel locking and rewriting the billing
account on every GET. These tests pin the fix:

- recent activity returns the same rows the old ``OR`` query did, now through
  two index-backed branches, and survives naive and aware timestamps together;
- the read-only holds return exactly what the reconciling path returns, for
  every reconciliation case, without writing anything;
- one dashboard request issues a fixed number of statements, none of them
  writes, however much history the student has.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import event, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.dashboard import service as dashboard_service
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry, AuthAuditLog
from cbpupsis_database.models.billing import (
    FeeStructure,
    StudentBillingAccount,
    StudentHold,
)
from cbpupsis_database.models.curriculum import Program
from cbpupsis_database.models.users import StudentProfile, User
from cbpupsis_shared.domains.audit import repository as audit_repository
from cbpupsis_shared.domains.audit import service as audit_service
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.billing import client as billing
from cbpupsis_shared.domains.billing import service as billing_service
from cbpupsis_shared.domains.users import client as users_client

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 17, 4, 0, tzinfo=UTC)

#: Statements one dashboard request issues (service only, auth excluded).
#: A new per-row query (an N+1) or a panel that starts writing changes this.
#: If a panel legitimately needs one more read, raise it in the same PR and
#: say why; never raise it to make a history-dependent count pass.
DASHBOARD_STATEMENTS = 13


async def _student(db: AsyncSession, number: str) -> tuple[User, Program]:
    program = Program(
        code=f"L{uuid.uuid4().hex[:8]}",
        name="Synthetic Latency Program",
        department="Computer Science",
        total_units_required=Decimal("140"),
    )
    user = User(
        email=f"latency-{number}@example.com",
        password_hash="x",
        is_active=True,
        display_name="Synthetic Student",
    )
    db.add_all([program, user])
    await db.flush()
    db.add(
        StudentProfile(
            user_id=user.id,
            student_number=number,
            program_id=program.id,
            year_level=2,
            enrollment_status="ENROLLED",
        )
    )
    await db.flush()
    return user, program


async def _term(db: AsyncSession, *, year: str, current: bool) -> AcademicTerm:
    term = AcademicTerm(
        academic_year=year,
        semester="First Semester",
        start_date=date(int(year[:4]), 8, 1),
        end_date=date(int(year[:4]) + 1, 1, 1),
        is_current=current,
        regular_enrollment_start=NOW - timedelta(days=60),
        regular_enrollment_end=NOW - timedelta(days=50),
        add_drop_deadline=NOW - timedelta(days=40),
        grade_submission_deadline=NOW + timedelta(days=30),
    )
    db.add(term)
    await db.flush()
    return term


def _old_auth_query(user_id: uuid.UUID, number: str, limit: int):
    """The pre-#338 statement, kept here as the regression oracle."""
    return (
        select(AuthAuditLog.id)
        .where(
            or_(AuthAuditLog.user_id == user_id, AuthAuditLog.attempted_id == number)
        )
        .order_by(AuthAuditLog.created_at.desc())
        .limit(limit)
    )


def _old_audit_query(user_id: uuid.UUID, limit: int):
    return (
        select(AuditEntry.id)
        .where(
            or_(AuditEntry.actor_id == user_id, AuditEntry.target_id == str(user_id))
        )
        .order_by(AuditEntry.occurred_at.desc())
        .limit(limit)
    )


async def _seed_activity(
    db: AsyncSession, user: User, number: str, other: User, count: int
) -> None:
    """Rows matching by account, by typed number, by both, and other students."""
    for i in range(count):
        at = NOW - timedelta(minutes=3 * i)
        kind = i % 3
        db.add(
            AuthAuditLog(
                id=uuid.uuid4(),
                # 0: signed in (both match), 1: typed number only, 2: by email
                user_id=None if kind == 1 else user.id,
                attempted_id=user.email[:50] if kind == 2 else number,
                success=kind != 1,
                failure_reason="Incorrect password entered." if kind == 1 else None,
                created_at=at,
            )
        )
        db.add(
            AuthAuditLog(
                id=uuid.uuid4(),
                user_id=other.id,
                attempted_id="2099-99999-LT-0",
                success=True,
                created_at=at - timedelta(seconds=30),
            )
        )
        db.add(
            AuditEntry(
                action="profile.updated" if i % 2 else "enrollment.submitted",
                actor_id=user.id if i % 2 else None,
                target_type="user",
                target_id=None if i % 2 else str(user.id),
                payload={},
                occurred_at=at - timedelta(minutes=1),
            )
        )
        db.add(
            AuditEntry(
                action="profile.updated",
                actor_id=other.id,
                target_type="user",
                target_id=str(other.id),
                payload={},
                occurred_at=at - timedelta(seconds=90),
            )
        )
    await db.commit()


class TestRecentActivity:
    @pytest.mark.parametrize("limit", [1, 5, 10, 50])
    async def test_issue_338_same_rows_as_the_or_query(
        self, db: AsyncSession, limit: int
    ) -> None:
        number = "2099-00001-LT-0"
        user, _ = await _student(db, number)
        other, _ = await _student(db, "2099-00002-LT-0")
        await _seed_activity(db, user, number, other, count=40)

        auth = await audit_repository.list_student_auth_events(
            db, user_id=user.id, student_number=number, limit=limit
        )
        audit = await audit_repository.list_student_audit_entries(
            db, user_id=user.id, limit=limit
        )

        assert [r.id for r in auth] == list(
            await db.scalars(_old_auth_query(user.id, number, limit))
        )
        assert [r.id for r in audit] == list(
            await db.scalars(_old_audit_query(user.id, limit))
        )

    async def test_issue_338_a_row_matching_both_keys_appears_once(
        self, db: AsyncSession
    ) -> None:
        number = "2099-00003-LT-0"
        user, _ = await _student(db, number)
        db.add(
            AuthAuditLog(
                id=uuid.uuid4(),
                user_id=user.id,
                attempted_id=number,
                success=True,
                created_at=NOW,
            )
        )
        await db.commit()

        rows = await audit_repository.list_student_auth_events(
            db, user_id=user.id, student_number=number, limit=10
        )
        activity = await audit_service.list_student_recent_activity(
            db, user_id=user.id, student_number=number, limit=10
        )

        assert len(rows) == 1
        assert [a.type for a in activity] == ["LOGIN_SUCCESS"]

    async def test_issue_338_naive_and_aware_timestamps_sort_together(
        self, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PostgreSQL returns auth_audit_logs.created_at naive (UTC) and
        audit_entries.occurred_at aware; the merge must not raise TypeError."""
        naive_new = SimpleNamespace(
            id=uuid.uuid4(),
            success=True,
            failure_reason=None,
            created_at=datetime(2026, 12, 17, 4, 0),
        )
        naive_old = SimpleNamespace(
            id=uuid.uuid4(),
            success=False,
            failure_reason=None,
            created_at=datetime(2026, 12, 17, 2, 0),
        )
        aware_mid = SimpleNamespace(
            id=uuid.uuid4(),
            action="password.changed",
            payload={},
            occurred_at=datetime(2026, 12, 17, 11, 0, tzinfo=_utc8()),  # 03:00Z
        )

        async def auth_events(*_a, **_k):
            return [naive_new, naive_old]

        async def audit_entries(*_a, **_k):
            return [aware_mid]

        monkeypatch.setattr(audit_repository, "list_student_auth_events", auth_events)
        monkeypatch.setattr(
            audit_repository, "list_student_audit_entries", audit_entries
        )

        activity = await audit_service.list_student_recent_activity(
            db, user_id=uuid.uuid4(), student_number="2099-00004-LT-0", limit=10
        )

        assert [a.type for a in activity] == [
            "LOGIN_SUCCESS",
            "PASSWORD_CHANGED",
            "LOGIN_FAILED",
        ]
        assert activity[0].occurred_at == "2026-12-17T12:00:00+08:00"

    async def test_issue_338_auth_branches_use_their_indexes(
        self, db: AsyncSession
    ) -> None:
        """EXPLAIN on SQLite: each branch searches its own index, no full scan."""
        stmt = audit_repository._newest_of_either(
            (AuthAuditLog.id, AuthAuditLog.created_at),
            AuthAuditLog.created_at,
            AuthAuditLog.user_id == uuid.uuid4(),
            AuthAuditLog.attempted_id == "2099-00005-LT-0",
            10,
        )
        compiled = stmt.compile(
            dialect=db.bind.dialect, compile_kwargs={"literal_binds": True}
        )
        plan = " | ".join(
            str(row[-1])
            for row in (await db.execute(text(f"EXPLAIN QUERY PLAN {compiled}"))).all()
        )

        assert "ix_auth_audit_logs_user_created" in plan, plan
        assert "ix_auth_audit_logs_attempted_created" in plan, plan
        assert "SCAN auth_audit_logs" not in plan, plan


def _utc8():
    from datetime import timezone

    return timezone(timedelta(hours=8))


# --------------------------------------------------------------------- holds


async def _billing_student(
    db: AsyncSession, number: str, *, qualified: bool
) -> SimpleNamespace:
    user, program = await _student(db, number)
    profile = await db.scalar(
        select(StudentProfile).where(StudentProfile.user_id == user.id)
    )
    profile.fhe_qualified = qualified
    term = await _term(db, year="2026-2027", current=True)
    fee = FeeStructure(
        program_id=program.id,
        academic_term_id=term.id,
        tuition_per_unit=Decimal("100.00"),
        registration_fee=Decimal("50.00"),
        lab_fee=Decimal("20.00"),
        misc_fee=Decimal("10.00"),
        subsidy_covered_fees=["TUITION", "REGISTRATION", "LAB", "MISC"],
    )
    db.add(fee)
    await db.flush()
    return SimpleNamespace(user=user, profile=profile, term=term, program=program)


async def _assess(db: AsyncSession, s: SimpleNamespace, due: date) -> None:
    await billing.stage_assessment(
        db,
        student_id=s.user.id,
        term_id=s.term.id,
        courses=[billing.AssessmentCourse(section_id=uuid.uuid4(), units=Decimal(3))],
        due_date=due,
    )
    await db.commit()


async def _case_no_account(db, s):
    return None


async def _case_not_yet_due(db, s):
    await _assess(db, s, date(2099, 1, 1))


async def _case_overdue_unpaid(db, s):
    await _assess(db, s, date(2026, 11, 1))


async def _case_subsidy_withdrawn_and_overdue(db, s):
    await _assess(db, s, date(2026, 11, 1))
    s.profile.fhe_qualified = False
    await db.commit()


async def _case_subsidy_granted_not_due(db, s):
    s.profile.fhe_qualified = False
    await db.commit()
    await _assess(db, s, date(2099, 1, 1))
    s.profile.fhe_qualified = True
    await db.commit()


async def _case_overdue_paid_in_full(db, s):
    await _assess(db, s, date(2026, 11, 1))
    row = await db.scalar(select(StudentBillingAccount))
    row.amount_paid = row.gross_amount - row.fhe_subsidy_amount
    await db.commit()


async def _case_fine_already_applied(db, s):
    await _assess(db, s, date(2026, 11, 1))
    row = await db.scalar(select(StudentBillingAccount))
    row.late_penalty_amount = Decimal("100.00")
    row.late_penalty_applied_at = NOW - timedelta(days=10)
    await db.commit()


async def _case_corrupt_snapshot_overdue(db, s):
    await _assess(db, s, date(2026, 11, 1))
    row = await db.scalar(select(StudentBillingAccount))
    row.assessment_snapshot = {"version": 99}
    await db.commit()


async def _case_program_changed(db, s):
    await _assess(db, s, date(2026, 11, 1))
    other = Program(
        code="LMOVED",
        name="Other",
        department="CS",
        total_units_required=Decimal("140"),
    )
    db.add(other)
    await db.flush()
    s.profile.program_id = other.id
    await db.commit()


async def _case_older_term_debt_and_stored_holds(db, s):
    await _assess(db, s, date(2026, 11, 1))
    old = await _term(db, year="2025-2026", current=False)
    db.add_all(
        [
            StudentBillingAccount(
                student_id=s.user.id,
                academic_term_id=old.id,
                gross_amount=Decimal("500.00"),
                fhe_subsidy_amount=Decimal("0.00"),
                amount_paid=Decimal("125.50"),
                due_date=date(2026, 1, 15),
            ),
            StudentHold(
                student_id=s.user.id,
                hold_type="FINANCIAL",
                office="Accounting Office",
                description="Unpaid laboratory breakage",
                blocks_enrollment=True,
            ),
            StudentHold(
                student_id=s.user.id,
                hold_type="LIBRARY",
                office="Library",
                description="Unreturned book",
                blocks_enrollment=False,
            ),
        ]
    )
    s.profile.has_academic_hold = True
    await db.commit()


HOLD_CASES = {
    "no_account": (_case_no_account, True),
    "not_yet_due": (_case_not_yet_due, False),
    "overdue_unpaid_fine_projected": (_case_overdue_unpaid, False),
    "subsidy_withdrawn_and_overdue": (_case_subsidy_withdrawn_and_overdue, True),
    "subsidy_granted_not_due": (_case_subsidy_granted_not_due, True),
    "overdue_paid_in_full": (_case_overdue_paid_in_full, False),
    "fine_already_applied": (_case_fine_already_applied, False),
    "corrupt_snapshot_overdue": (_case_corrupt_snapshot_overdue, False),
    "program_changed": (_case_program_changed, False),
    "older_term_debt_and_stored_holds": (
        _case_older_term_debt_and_stored_holds,
        False,
    ),
}


class TestReadOnlyHolds:
    @pytest.mark.parametrize("case", sorted(HOLD_CASES))
    async def test_issue_338_read_only_holds_match_the_reconciling_path(
        self, db: AsyncSession, case: str
    ) -> None:
        setup, qualified = HOLD_CASES[case]
        s = await _billing_student(db, "2099-00010-LT-0", qualified=qualified)
        sid, term_id = s.user.id, s.term.id
        await db.commit()
        await setup(db, s)

        # The old dashboard path: lock, reconcile, stage writes, never commit.
        profile = await users_client.get_student_profile(db, sid)
        before = await billing_service.get_student_holds(
            db,
            student_id=sid,
            has_academic_hold=profile.has_academic_hold,
            as_of=NOW,
        )
        await db.rollback()

        profile = await users_client.get_student_profile(db, sid)
        writes: list[str] = []

        def record(_c, _cur, statement, _p, _ctx, _many):
            if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
                writes.append(statement)

        engine = db.bind.sync_engine
        event.listen(engine, "before_cursor_execute", record)
        try:
            after = await billing.get_student_holds_read_only(
                db,
                student_id=sid,
                profile=profile,
                current_term_id=term_id,
                as_of=NOW,
            )
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert [h.model_dump() for h in after] == [h.model_dump() for h in before]
        assert writes == []
        assert not db.new and not db.dirty

    async def test_issue_338_projected_fine_shows_in_the_amount(
        self, db: AsyncSession
    ) -> None:
        """Guards the oracle: the overdue case really carries the projected fine."""
        s = await _billing_student(db, "2099-00011-LT-0", qualified=False)
        await db.commit()
        await _case_overdue_unpaid(db, s)
        profile = await users_client.get_student_profile(db, s.user.id)

        holds = await billing.get_student_holds_read_only(
            db,
            student_id=s.user.id,
            profile=profile,
            current_term_id=s.term.id,
            as_of=NOW,
        )

        # 3 units x 100 + 50 + 20 + 10 = 380, plus the 100.00 late fine.
        assert [(h.type, h.amount_outstanding) for h in holds] == [
            ("FINANCIAL", "480.00")
        ]
        row = await db.scalar(select(StudentBillingAccount))
        assert row.late_penalty_applied_at is None


# ----------------------------------------------------------- statement count


async def _count_dashboard_statements(
    db: AsyncSession, user: User
) -> tuple[int, list[str]]:
    statements: list[str] = []

    def record(_c, _cur, statement, _p, _ctx, _many):
        statements.append(statement)

    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = await dashboard_service.get_dashboard(
            db, user=CurrentUser(id=user.id, email=user.email, role="student")
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status == "success"
    return len(statements), statements


class TestDashboardStatementCount:
    async def test_issue_338_statement_count_is_fixed_and_read_only(
        self, db: AsyncSession
    ) -> None:
        quiet, _ = await _student(db, "2099-00020-LT-0")
        busy_number = "2099-00021-LT-0"
        s = await _billing_student(db, busy_number, qualified=False)
        await db.commit()
        await _case_older_term_debt_and_stored_holds(db, s)
        for i in range(8):
            db.add(
                StudentHold(
                    student_id=s.user.id,
                    hold_type=f"OFFICE{i}",
                    office="Registrar",
                    description="Synthetic hold",
                    blocks_enrollment=bool(i % 2),
                )
            )
        await db.commit()
        await _seed_activity(db, s.user, busy_number, quiet, count=60)

        quiet_count, _ = await _count_dashboard_statements(db, quiet)
        busy_count, busy_statements = await _count_dashboard_statements(db, s.user)

        assert quiet_count == busy_count == DASHBOARD_STATEMENTS, (
            quiet_count,
            busy_count,
        )
        assert not [
            st
            for st in busy_statements
            if st.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}
            or "FOR UPDATE" in st.upper()
        ]
