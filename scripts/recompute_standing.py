"""Scheduled job computing and storing term-close academic standing.

Run at term close (or on demand for a specific term)::

    uv run python -m scripts.recompute_standing --term-id <uuid>

Without ``--term-id`` this uses the current term. The daily worker job
(``cbpupsis_shared.jobs``) uses the newest closed term instead, because a term
still in progress has only some of its marks.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.logging import configure_logging
from cbpupsis_shared import jobs
from cbpupsis_shared.domains.academics import client as academics

configure_logging()


async def run_recompute_standing(*, term_id: uuid.UUID | None = None) -> jobs.JobCounts:
    """Validate runtime grants and recompute standing for ``term_id`` or current."""

    async def job(db: AsyncSession) -> jobs.JobCounts:
        resolved = term_id
        if resolved is None:
            current = await academics.get_current_term(db)
            if current is None:
                return {"processed": 0, "tier_changes": 0}
            resolved = current.id
        return await jobs.recompute_standing(db, term_id=resolved)

    return await jobs.run_standalone("recompute_standing", job)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute and store term-close academic standing tiers."
    )
    parser.add_argument(
        "--term-id",
        default=None,
        help="Optional academic term UUID (defaults to the current term).",
    )
    args = parser.parse_args()
    parsed_id = uuid.UUID(args.term_id) if args.term_id else None
    asyncio.run(run_recompute_standing(term_id=parsed_id))


if __name__ == "__main__":
    main()
