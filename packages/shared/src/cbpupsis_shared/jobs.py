"""The scheduled jobs: what the worker Lambda and the ``scripts`` both run.

Deployed, the outbox worker Lambda runs a job when its event names one
(``{"job": "daily"}``, see :func:`cbpupsis_shared.worker.lambda_handler`). Its
image holds only the kernel packages, so the logic lives here rather than in
``scripts/``; the scripts are thin command lines over the same functions.

Every job takes a session, commits its own work, returns plain counts, and is
safe to rerun: notices are keyed so a student hears once, and a job that finds
nothing new changes nothing. Logs and results carry counts, never personal data.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_database.runtime import validate_runtime_engine
from cbpupsis_database.session import AsyncSessionLocal, engine
from cbpupsis_shared.domains.academic_standing import client as academic_standing
from cbpupsis_shared.domains.academics import client as academics
from cbpupsis_shared.domains.billing import client as billing
from cbpupsis_shared.domains.evaluations import client as evaluations
from cbpupsis_shared.domains.grade_appeals import client as grade_appeals
from cbpupsis_shared.domains.grading import client as grading
from cbpupsis_shared.outbox import notify_wakeup

logger = logging.getLogger(__name__)

MANILA = timezone(timedelta(hours=8))

#: What a job reports: numbers, and whether a duplicate run was skipped.
JobCounts = dict[str, int]
Job = Callable[[AsyncSession], Awaitable[JobCounts]]


class UnknownJobError(ValueError):
    """The event names a job this worker does not have."""


class JobRunError(RuntimeError):
    """One or more jobs of a combined run failed; the others still ran."""


def default_run_key(as_of: datetime | None = None) -> str:
    """Return the canonical ``inc-expiry-YYYY-MM-DD`` run key."""
    instant = as_of or datetime.now(UTC)
    return f"inc-expiry-{instant.astimezone(MANILA).date().isoformat()}"


async def expire_incompletes(
    db: AsyncSession, *, run_key: str | None = None, as_of: datetime | None = None
) -> JobCounts:
    """Send INC deadline reminders, then convert overdue INC marks to 5.00."""
    reminders = await grading.remind_pending_incompletes(db, as_of=as_of)
    result = await grading.expire_overdue_incompletes(
        db, run_key=run_key or default_run_key(as_of), as_of=as_of
    )
    if result.converted > 0 or reminders.reminded > 0:
        await notify_wakeup(db)
    return {
        "reminded": reminders.reminded,
        "processed": result.processed,
        "converted": result.converted,
        "skipped_duplicate_run": int(result.skipped_duplicate_run),
    }


async def notify_evaluation_periods(
    db: AsyncSession, *, as_of: datetime | None = None
) -> JobCounts:
    """Tell students with pending evaluations, once per period, that it is open."""
    staged = await evaluations.notify_open_periods(db, as_of=as_of)
    if staged > 0:
        await notify_wakeup(db)
    return {"notified": staged}


async def _last_closed_term_id(db: AsyncSession, now: datetime) -> uuid.UUID | None:
    """The newest term that has ended and is past its grade submission deadline."""
    today = now.astimezone(MANILA).date()

    def closed_on(term) -> date:
        # SQLite drops the zone; every stored instant is UTC.
        deadline = term.grade_submission_deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return max(term.end_date, deadline.astimezone(MANILA).date())

    closed = [t for t in await academics.list_all_terms(db) if closed_on(t) < today]
    if not closed:
        return None
    return max(closed, key=lambda t: (t.start_date, t.end_date, str(t.id))).id


async def recompute_standing(
    db: AsyncSession,
    *,
    term_id: uuid.UUID | None = None,
    as_of: datetime | None = None,
) -> JobCounts:
    """Store term-close standing for ``term_id``, or the newest closed term.

    Standing is a term-close result. Run daily on the term in progress it would
    judge a student on the first few marks posted, and mail a new tier each time
    another mark arrived, so the default waits for the term to close. Later
    daily runs only write what a late or corrected mark really changed.
    """
    resolved = term_id or await _last_closed_term_id(db, as_of or datetime.now(UTC))
    if resolved is None:
        logger.info("academic_standing.no_closed_term")
        return {"processed": 0, "tier_changes": 0}
    result = await academic_standing.recompute_standing(db, resolved)
    if result.tier_changes > 0:
        await notify_wakeup(db)
    return {"processed": result.processed, "tier_changes": result.tier_changes}


async def escalate_grade_appeals(
    db: AsyncSession, *, as_of: datetime | None = None
) -> JobCounts:
    """Send appeals with no faculty action in 14 days to the Department Chair."""
    result = await grade_appeals.escalate_overdue_appeals(db, as_of=as_of)
    if result.escalated > 0:
        await notify_wakeup(db)
    return {"escalated": result.escalated}


async def notify_overdue_accounts(
    db: AsyncSession, *, as_of: datetime | None = None
) -> JobCounts:
    """Stage the overdue notice, once per account, past the due date."""
    notified = await billing.sweep_overdue_accounts(db, as_of=as_of)
    if notified > 0:
        await notify_wakeup(db)
    return {"notified": notified}


async def reencrypt_pii(db: AsyncSession) -> JobCounts:
    """Move stored personal data to the current key. Run on demand, not daily."""
    # Imported here so the daily jobs never depend on this one-off being loadable.
    from cbpupsis_shared.domains.users.client import (  # noqa: PLC0415
        reencrypt_pii as reencrypt,
    )

    return {"changed": await reencrypt(db)}


#: The ``daily`` run, in order: marks first, then the standing that reads them,
#: then the notices, which depend on nothing else here.
DAILY_JOBS: dict[str, Job] = {
    "expire_incompletes": expire_incompletes,
    "recompute_standing": recompute_standing,
    "escalate_grade_appeals": escalate_grade_appeals,
    "notify_evaluation_periods": notify_evaluation_periods,
    "notify_overdue_accounts": notify_overdue_accounts,
}
DAILY = "daily"
JOBS: dict[str, Job] = {**DAILY_JOBS, "reencrypt_pii": reencrypt_pii}


async def run_in_session(name: str, job: Job) -> JobCounts:
    """Run one job in its own session and log its counts."""
    async with AsyncSessionLocal() as db:
        counts = await job(db)
    logger.info("job.completed", extra={"job": name, **counts})
    return counts


async def run_standalone(name: str, job: Job) -> JobCounts:
    """Validate the runtime grants, run one job, and release the connections.

    The engine is disposed every time: on Lambda each invocation runs its own
    event loop, and a pooled connection bound to the previous one fails.
    """
    try:
        await validate_runtime_engine(engine, settings.audit_runtime_role)
        return await run_in_session(name, job)
    finally:
        await engine.dispose()


async def _run_before(deadline: float | None, name: str, job: Job) -> JobCounts:
    """Run a job, cancelling it at ``deadline`` so it rolls back cleanly."""
    if deadline is None:
        return await run_in_session(name, job)
    async with asyncio.timeout(max(deadline - time.monotonic(), 0.0)):
        return await run_in_session(name, job)


async def run_job(name: object, *, deadline: float | None = None) -> dict[str, object]:
    """Run the named job, or every daily job for ``daily``.

    ``deadline`` is a ``time.monotonic()`` value: a job still running then is
    cancelled, and its open transaction rolls back. In a ``daily`` run each job
    is isolated: a failure is logged, the rest still run, and the run raises at
    the end so the invocation is recorded as failed.
    """
    if not isinstance(name, str) or (name != DAILY and name not in JOBS):
        raise UnknownJobError(f"Unknown job: {name!r}")
    try:
        await validate_runtime_engine(engine, settings.audit_runtime_role)
        if name != DAILY:
            counts = await _run_before(deadline, name, JOBS[name])
            return {"job": name, "ok": True, **counts}

        results: dict[str, JobCounts] = {}
        failed: list[str] = []
        for job_name, job in DAILY_JOBS.items():
            try:
                results[job_name] = await _run_before(deadline, job_name, job)
            except Exception:  # isolated on purpose: see the docstring
                logger.exception("job.failed", extra={"job": job_name})
                failed.append(job_name)
        if failed:
            raise JobRunError(f"Daily jobs failed: {', '.join(failed)}")
        return {"job": DAILY, "ok": True, **results}
    finally:
        await engine.dispose()
