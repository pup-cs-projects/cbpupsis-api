"""Thin service adapter forwarding admin standing-appeal calls."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academic_standing import client as academic_standing
from cbpupsis_shared.domains.academic_standing.schemas import StandingAppealRead


async def list_appeals(
    db: AsyncSession,
    *,
    position: str,
    department_id: str | None,
    college_id: str | None,
) -> list[StandingAppealRead]:
    return await academic_standing.list_admin_appeals(
        db,
        position=position,
        department=department_id,
        college=college_id,
    )


async def get_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    position: str,
    department_id: str | None,
    college_id: str | None,
) -> StandingAppealRead:
    return await academic_standing.get_admin_appeal(
        db,
        appeal_id=appeal_id,
        position=position,
        department=department_id,
        college=college_id,
    )


async def decide_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    decision: str,
    remarks: str | None,
    reviewer_id: uuid.UUID,
    position: str,
    department_id: str | None,
    college_id: str | None,
    client_ip: str | None,
) -> StandingAppealRead:
    return await academic_standing.decide_appeal(
        db,
        appeal_id=appeal_id,
        decision=decision,
        remarks=remarks,
        reviewer_id=reviewer_id,
        position=position,
        department=department_id,
        college=college_id,
        client_ip=client_ip,
    )
