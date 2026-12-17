"""Daily job sending stale grade appeals to the Department Chair (US-FORM-002).

Every appeal still Pending Faculty 14 calendar days (Asia/Manila) after filing
moves to Pending Chair, and its student and faculty member are notified. Safe
to rerun: an escalated appeal is no longer Pending Faculty. Run on a schedule
(EventBridge Scheduler firing one task per day)::

    uv run python -m scripts.escalate_grade_appeals
    uv run python -m scripts.escalate_grade_appeals --as-of 2027-01-31T00:00:00+08:00
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime

from cbpupsis_core.config import settings
from cbpupsis_core.logging import configure_logging
from cbpupsis_database.runtime import validate_runtime_engine
from cbpupsis_database.session import AsyncSessionLocal, engine
from cbpupsis_shared.domains.grade_appeals.client import (
    GradeAppealEscalationResult,
    escalate_overdue_appeals,
)
from cbpupsis_shared.outbox import notify_wakeup

configure_logging()
logger = logging.getLogger(__name__)


async def run_escalation(
    *, as_of: datetime | None = None
) -> GradeAppealEscalationResult:
    """Validate runtime grants and run one escalation sweep."""
    await validate_runtime_engine(engine, settings.audit_runtime_role)
    try:
        async with AsyncSessionLocal() as db:
            result = await escalate_overdue_appeals(db, as_of=as_of)
            if result.escalated > 0:
                await notify_wakeup(db)
        logger.info(
            "grade_appeals.escalation_completed",
            extra={"escalated": result.escalated},
        )
        return result
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Escalate grade appeals with no faculty action in 14 days."
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional ISO-8601 reference time (default now), for backfills.",
    )
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    asyncio.run(run_escalation(as_of=as_of))


if __name__ == "__main__":
    main()
