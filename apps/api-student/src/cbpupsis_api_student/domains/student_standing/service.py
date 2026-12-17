"""Thin service adapter forwarding student standing calls to shared domain."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academic_standing import client as academic_standing
from cbpupsis_shared.domains.academic_standing.schemas import (
    CreateStandingAppealRequest,
    StandingAppealRead,
    StandingRead,
)


async def get_standing(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    target_student_id: uuid.UUID | None = None,
) -> StandingRead:
    return await academic_standing.get_student_standing(
        db, student_id=student_id, target_student_id=target_student_id
    )


async def file_appeal(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    payload: CreateStandingAppealRequest,
    client_ip: str | None,
) -> StandingAppealRead:
    return await academic_standing.file_appeal(
        db, student_id=student_id, payload=payload, client_ip=client_ip
    )


async def list_appeals(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[StandingAppealRead]:
    return await academic_standing.list_student_appeals(db, student_id=student_id)


async def get_appeal(
    db: AsyncSession, *, student_id: uuid.UUID, appeal_id: uuid.UUID
) -> StandingAppealRead:
    return await academic_standing.get_student_appeal(
        db, student_id=student_id, appeal_id=appeal_id
    )
