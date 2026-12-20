"""Daily INC job: deadline reminders, then overdue INC marks into 5.00.

Both steps are idempotent. Reminders go out once per INC at 90, 30, and 7 days
before the deadline (keyed in the outbox); the expiry sweep runs once per run
key.

Run on a schedule (deployed, the worker Lambda's ``daily`` job)::

    uv run python -m scripts.expire_incompletes
    uv run python -m scripts.expire_incompletes --run-key inc-expiry-2027-01-01
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime

from cbpupsis_core.logging import configure_logging
from cbpupsis_shared import jobs
from cbpupsis_shared.jobs import default_run_key

__all__ = ["default_run_key", "run_inc_expiry"]

configure_logging()


async def run_inc_expiry(
    *, run_key: str | None = None, as_of: datetime | None = None
) -> jobs.JobCounts:
    """Validate runtime grants and execute one idempotent INC expiry sweep."""
    return await jobs.run_standalone(
        "expire_incompletes",
        lambda db: jobs.expire_incompletes(db, run_key=run_key, as_of=as_of),
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Send INC deadline reminders, convert expired INC marks to 5.00, "
            "and recompute standing."
        )
    )
    parser.add_argument(
        "--run-key",
        default=None,
        help="Optional explicit idempotency key (default inc-expiry-YYYY-MM-DD).",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional ISO-8601 reference timestamp (for deterministic backfills).",
    )
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    asyncio.run(run_inc_expiry(run_key=args.run_key, as_of=as_of))


if __name__ == "__main__":
    main()
