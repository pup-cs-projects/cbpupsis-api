"""Internal client for the records_requests domain."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.records_requests import service

__all__ = ["has_issued_honorable_dismissal"]


async def has_issued_honorable_dismissal(
    db: AsyncSession,
    student_id: uuid.UUID,
) -> bool:
    """Return whether a student has an issued Certificate of Honorable Dismissal."""
    return await service.has_issued_honorable_dismissal(db, student_id)
