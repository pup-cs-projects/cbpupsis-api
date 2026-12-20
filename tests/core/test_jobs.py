"""Tests for the scheduled jobs the worker Lambda runs by name."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_shared import jobs, worker
from cbpupsis_shared.domains.users import client as users_client

NOW = datetime(2027, 1, 20, 2, tzinfo=UTC)


@pytest.fixture
def disposed(db: AsyncSession, monkeypatch) -> list[bool]:
    """Point the jobs at the test session; record each engine disposal."""
    calls: list[bool] = []

    class _Once:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *exc):
            await db.rollback()
            return False

    class _Engine:
        async def dispose(self) -> None:
            calls.append(True)

    async def _verified(*args) -> None:
        return None

    monkeypatch.setattr(jobs, "AsyncSessionLocal", _Once)
    monkeypatch.setattr(jobs, "engine", _Engine())
    monkeypatch.setattr(jobs, "validate_runtime_engine", _verified)
    return calls


def _fake_jobs(monkeypatch, *, failing: str | None = None) -> list[str]:
    ran: list[str] = []

    def make(name: str):
        async def job(db) -> dict[str, int]:
            ran.append(name)
            if name == failing:
                raise RuntimeError("boom")
            return {"count": 1}

        return job

    monkeypatch.setattr(jobs, "DAILY_JOBS", {n: make(n) for n in jobs.DAILY_JOBS})
    return ran


def _context(ms: int = 300_000) -> SimpleNamespace:
    return SimpleNamespace(get_remaining_time_in_millis=lambda: ms)


def test_the_handler_runs_the_named_job_and_not_the_drain(monkeypatch) -> None:
    async def _forbidden(**kwargs):
        raise AssertionError("a job event must not drain the outbox")

    seen: list[tuple[object, float]] = []

    async def _run_job(name, *, deadline):
        seen.append((name, deadline))
        return {"job": name, "ok": True, "escalated": 2}

    monkeypatch.setattr(worker, "_scheduled_run", _forbidden)
    monkeypatch.setattr(jobs, "run_job", _run_job)

    before = time.monotonic()
    result = worker.lambda_handler({"job": "escalate_grade_appeals"}, _context())

    assert result == {"job": "escalate_grade_appeals", "ok": True, "escalated": 2}
    assert before + 265 <= seen[0][1] <= time.monotonic() + 270


@pytest.mark.parametrize("name", ["nope", "", None, ["daily"]])
def test_an_unknown_job_raises(name) -> None:
    with pytest.raises(jobs.UnknownJobError):
        worker.lambda_handler({"job": name}, _context())


async def test_every_job_runs_on_an_empty_database_and_reruns(
    db: AsyncSession, disposed
) -> None:
    for _ in range(2):
        result = await jobs.run_job("daily", deadline=time.monotonic() + 60)
        assert result["ok"] is True
        assert list(result)[2:] == [
            "expire_incompletes",
            "recompute_standing",
            "escalate_grade_appeals",
            "notify_evaluation_periods",
            "notify_overdue_accounts",
        ]
    assert result["expire_incompletes"]["skipped_duplicate_run"] == 1
    assert len(disposed) == 2


async def test_one_failure_does_not_stop_the_rest_and_the_run_fails(
    disposed, monkeypatch
) -> None:
    ran = _fake_jobs(monkeypatch, failing="recompute_standing")

    with pytest.raises(jobs.JobRunError, match="recompute_standing"):
        await jobs.run_job("daily")

    assert ran == list(jobs.DAILY_JOBS)
    assert disposed == [True]


async def test_a_passed_deadline_fails_the_run(disposed, monkeypatch) -> None:
    async def _slow(db) -> dict[str, int]:
        await jobs.asyncio.sleep(30)
        return {}

    monkeypatch.setitem(jobs.JOBS, "expire_incompletes", _slow)
    with pytest.raises(TimeoutError):
        await jobs.run_job("expire_incompletes", deadline=time.monotonic() - 1)
    assert disposed == [True]


async def test_reencrypt_pii_reports_the_rows_changed(disposed, monkeypatch) -> None:
    async def _reencrypt(db) -> int:
        return 7

    monkeypatch.setattr(users_client, "reencrypt_pii", _reencrypt, raising=False)
    result = await jobs.run_job("reencrypt_pii")
    assert result == {"job": "reencrypt_pii", "ok": True, "changed": 7}
    assert "reencrypt_pii" not in jobs.DAILY_JOBS


async def test_standing_waits_for_the_term_to_close(
    db: AsyncSession, monkeypatch
) -> None:
    """A term in progress, or still taking grades, is never judged by the job."""

    def term(semester: str, start: date, end: date, grades_due: datetime):
        opened = datetime(start.year, start.month, 1, tzinfo=UTC)
        return AcademicTerm(
            academic_year="2026-2027",
            semester=semester,
            start_date=start,
            end_date=end,
            is_current=semester == "second",
            regular_enrollment_start=opened,
            regular_enrollment_end=opened + timedelta(days=10),
            add_drop_deadline=opened + timedelta(days=20),
            grade_submission_deadline=grades_due,
        )

    closed = term(
        "first",
        date(2026, 8, 1),
        date(2026, 12, 15),
        datetime(2027, 1, 5, tzinfo=UTC),
    )
    current = term(
        "second",
        date(2027, 1, 15),
        date(2027, 5, 30),
        datetime(2027, 6, 10, tzinfo=UTC),
    )
    db.add_all([closed, current])
    await db.commit()

    asked: list[object] = []

    async def _recompute(db, term_id):
        asked.append(term_id)
        return SimpleNamespace(processed=1, tier_changes=0)

    monkeypatch.setattr(jobs.academic_standing, "recompute_standing", _recompute)

    await jobs.recompute_standing(db, as_of=datetime(2027, 1, 3, tzinfo=UTC))
    assert asked == []
    await jobs.recompute_standing(db, as_of=NOW)
    assert asked == [closed.id]
