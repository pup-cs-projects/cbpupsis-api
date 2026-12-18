"""Daily job telling students with pending faculty evaluations a period is open.

Email template 11 ("Faculty Evaluation Period is Now Open"). Evaluation periods
are configured as data, so nothing publishes an event at the moment a period
opens; this job finds every active period open now and stages one notice per
student with a class still to evaluate. Each student hears once per period
(the outbox dedupe key), so a rerun is harmless.

Run on a schedule (EventBridge Scheduler firing one task per day)::

    uv run python -m scripts.notify_evaluation_periods
    uv run python -m scripts.notify_evaluation_periods --as-of 2027-05-02T09:00:00+08:00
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
from cbpupsis_shared.domains.evaluations.client import notify_open_periods
from cbpupsis_shared.outbox import notify_wakeup

configure_logging()
logger = logging.getLogger(__name__)


async def run_evaluation_notices(*, as_of: datetime | None = None) -> int:
    """Validate runtime grants and stage every owed evaluation notice."""
    await validate_runtime_engine(engine, settings.audit_runtime_role)
    try:
        async with AsyncSessionLocal() as db:
            staged = await notify_open_periods(db, as_of=as_of)
            if staged > 0:
                await notify_wakeup(db)
        logger.info("evaluations.period_notices_completed", extra={"staged": staged})
        return staged
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Tell students with pending evaluations that a period is open."
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional ISO-8601 reference timestamp (for deterministic backfills).",
    )
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    asyncio.run(run_evaluation_notices(as_of=as_of))


if __name__ == "__main__":
    main()
