"""Scheduled job computing and storing term-close academic standing.

Run at term close (or on demand for a specific term)::

    uv run python -m scripts.recompute_standing --term-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import uuid

from cbpupsis_core.config import settings
from cbpupsis_core.logging import configure_logging
from cbpupsis_database.runtime import validate_runtime_engine
from cbpupsis_database.session import AsyncSessionLocal, engine
from cbpupsis_shared.domains.academic_standing.client import (
    RecomputeStandingResult,
    recompute_standing,
)
from cbpupsis_shared.domains.academics import client as academics

configure_logging()
logger = logging.getLogger(__name__)


async def run_recompute_standing(
    *, term_id: uuid.UUID | None = None
) -> RecomputeStandingResult | None:
    """Validate runtime grants and recompute standing for ``term_id`` or current."""
    await validate_runtime_engine(engine, settings.audit_runtime_role)
    try:
        async with AsyncSessionLocal() as db:
            resolved_term_id = term_id
            if resolved_term_id is None:
                current = await academics.get_current_term(db)
                if current is None:
                    logger.warning("academic_standing.no_current_term")
                    return None
                resolved_term_id = current.id
            result = await recompute_standing(db, resolved_term_id)
        logger.info("academic_standing.recompute_completed", extra=result.model_dump())
        return result
    finally:
        await engine.dispose()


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
