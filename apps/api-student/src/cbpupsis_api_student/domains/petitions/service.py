"""Merge the caller's own requests from every owning domain into one list."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.petitions.constants import MAX_LIMIT, STATUSES
from cbpupsis_api_student.domains.petitions.exceptions import (
    InvalidPetitionQueryError,
)
from cbpupsis_api_student.domains.petitions.schemas import PetitionPage
from cbpupsis_api_student.domains.petitions.sources import SOURCES
from cbpupsis_core.logging import logged


def _validate(*, kind, status, limit, offset) -> None:
    if kind is not None and kind not in SOURCES:
        raise InvalidPetitionQueryError(
            "Unknown kind.", field="kind", allowed=SOURCES.keys()
        )
    if status is not None and status not in STATUSES:
        raise InvalidPetitionQueryError(
            "Unknown status.", field="status", allowed=STATUSES
        )
    if not 1 <= limit <= MAX_LIMIT:
        raise InvalidPetitionQueryError(
            f"limit must be from 1 to {MAX_LIMIT}.", field="limit"
        )
    if offset < 0:
        raise InvalidPetitionQueryError("offset must be 0 or more.", field="offset")


@logged("petitions.list_petitions", fields=("student_id",))
async def list_petitions(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    kind: str | None = None,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> PetitionPage:
    """The caller's own requests of every kind, newest first (AC-FORM-003.1)."""
    _validate(kind=kind, status=status, limit=limit, offset=offset)
    kinds = [kind] if kind is not None else list(SOURCES)
    items = []
    for name in kinds:
        items.extend(await SOURCES[name](db, student_id))
    if status is not None:
        items = [item for item in items if item.status == status]
    items.sort(key=lambda item: (item.filed_at, str(item.id)), reverse=True)
    return PetitionPage(
        items=items[offset : offset + limit],
        total=len(items),
        limit=limit,
        offset=offset,
    )
