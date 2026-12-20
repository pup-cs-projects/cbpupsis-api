"""Daily job sending stale grade appeals to the Department Chair (US-FORM-002).

Every appeal still Pending Faculty 14 calendar days (Asia/Manila) after filing
moves to Pending Chair, and its student and faculty member are notified. Safe
to rerun: an escalated appeal is no longer Pending Faculty. Run on a schedule
(deployed, the worker Lambda's ``daily`` job)::

    uv run python -m scripts.escalate_grade_appeals
    uv run python -m scripts.escalate_grade_appeals --as-of 2027-01-31T00:00:00+08:00
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime

from cbpupsis_core.logging import configure_logging
from cbpupsis_shared import jobs

configure_logging()


async def run_escalation(*, as_of: datetime | None = None) -> jobs.JobCounts:
    """Validate runtime grants and run one escalation sweep."""
    return await jobs.run_standalone(
        "escalate_grade_appeals",
        lambda db: jobs.escalate_grade_appeals(db, as_of=as_of),
    )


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
