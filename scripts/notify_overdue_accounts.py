"""Daily job sending the overdue notice to every student account that owes one.

US-ADM-004. Overdue was previously noticed only when a student opened their
account or holds; this sweep makes the notice independent of that. Each account
is notified once per due date (``overdue_notified_at`` plus the email's dedupe
key), so a rerun is harmless.

Run on a schedule (EventBridge Scheduler firing one task per day)::

    uv run python -m scripts.notify_overdue_accounts
    uv run python -m scripts.notify_overdue_accounts --as-of 2027-01-02T09:00:00+08:00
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
from cbpupsis_shared.domains.billing.client import sweep_overdue_accounts
from cbpupsis_shared.outbox import notify_wakeup

configure_logging()
logger = logging.getLogger(__name__)


async def run_overdue_sweep(*, as_of: datetime | None = None) -> int:
    """Validate runtime grants and stage every owed overdue notice."""
    await validate_runtime_engine(engine, settings.audit_runtime_role)
    try:
        async with AsyncSessionLocal() as db:
            notified = await sweep_overdue_accounts(db, as_of=as_of)
            if notified > 0:
                await notify_wakeup(db)
        logger.info("billing.overdue_sweep_completed", extra={"notified": notified})
        return notified
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stage the overdue notice for accounts past their due date."
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional ISO-8601 reference timestamp (for deterministic backfills).",
    )
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    asyncio.run(run_overdue_sweep(as_of=as_of))


if __name__ == "__main__":
    main()
