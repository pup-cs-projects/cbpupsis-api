"""Internal client for the academics domain: the extraction swap point."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academics import service
from cbpupsis_shared.domains.academics.schemas import (
    AcademicEventRead,
    AcademicPeriodRead,
    AcademicTermRead,
    HolidayRead,
)
from cbpupsis_shared.domains.academics.service import (
    correction_window_terms,
    create_term,
    holidays,
    next_term,
    record_terms,
    resolve_term,
    update_term,
)

__all__ = [
    "AcademicEventRead",
    "AcademicPeriodRead",
    "AcademicTermRead",
    "HolidayRead",
    "correction_window_terms",
    "create_term",
    "get_academic_term",
    "get_current_term",
    "get_next_term",
    "get_term",
    "get_term_by_id",
    "get_term_periods",
    "holidays",
    "list_all_terms",
    "list_upcoming_events",
    "next_term",
    "record_terms",
    "resolve_term",
    "update_term",
]


async def get_current_term(db: AsyncSession) -> AcademicTermRead | None:
    return await service.get_current_term(db)


async def get_next_term(db: AsyncSession) -> AcademicTermRead | None:
    return await service.get_next_term(db)


async def list_all_terms(db: AsyncSession) -> list[AcademicTermRead]:
    return await service.list_all_terms(db)


async def get_term(
    db: AsyncSession, academic_year: str, semester: str
) -> AcademicTermRead | None:
    return await service.get_term(db, academic_year, semester)


async def get_academic_term(
    db: AsyncSession, term_id: uuid.UUID
) -> AcademicTermRead | None:
    return await service.get_academic_term(db, term_id)


async def get_term_by_id(
    db: AsyncSession, term_id: uuid.UUID
) -> AcademicTermRead | None:
    return await service.get_term_by_id(db, term_id)


def get_term_periods(
    term: AcademicTermRead, as_of: datetime | None = None
) -> list[AcademicPeriodRead]:
    return service.get_term_periods(term, as_of)


async def list_upcoming_events(
    db: AsyncSession, term_id: uuid.UUID, limit: int = 10
) -> list[AcademicEventRead]:
    return await service.list_upcoming_events(db, term_id, limit=limit)
