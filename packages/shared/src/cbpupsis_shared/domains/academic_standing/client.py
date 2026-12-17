"""Internal client for the academic_standing domain."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.academic_standing import service
from cbpupsis_shared.domains.academic_standing.schemas import (
    CreateStandingAppealRequest,
    DecideStandingAppealRequest,
    RecomputeStandingResult,
    StandingAppealRead,
    StandingComputationRead,
    StandingRead,
)
from cbpupsis_shared.domains.academic_standing.service import (
    compute_standing,
    consequence_for,
    evaluate_standing_tier,
    get_student_scholastic_standing,
    recompute_standing,
    unit_reduction_for,
)
from cbpupsis_shared.domains.grading.schemas import ScholasticStandingRead

__all__ = [
    "CreateStandingAppealRequest",
    "DecideStandingAppealRequest",
    "RecomputeStandingResult",
    "ScholasticStandingRead",
    "StandingAppealRead",
    "StandingComputationRead",
    "StandingRead",
    "compute_standing",
    "consequence_for",
    "decide_appeal",
    "evaluate_standing_tier",
    "file_appeal",
    "get_admin_appeal",
    "get_student_appeal",
    "get_student_scholastic_standing",
    "get_student_standing",
    "list_admin_appeals",
    "list_student_appeals",
    "recompute_standing",
    "standing_report_counts",
    "unit_reduction_for",
]


async def get_student_standing(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    target_student_id: uuid.UUID | None = None,
) -> StandingRead:
    return await service.get_student_standing(
        db, student_id=student_id, target_student_id=target_student_id
    )


async def file_appeal(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    payload: CreateStandingAppealRequest,
    client_ip: str | None = None,
) -> StandingAppealRead:
    return await service.file_appeal(
        db, student_id=student_id, payload=payload, client_ip=client_ip
    )


async def list_student_appeals(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[StandingAppealRead]:
    return await service.list_student_appeals(db, student_id=student_id)


async def get_student_appeal(
    db: AsyncSession, *, student_id: uuid.UUID, appeal_id: uuid.UUID
) -> StandingAppealRead:
    return await service.get_student_appeal(
        db, student_id=student_id, appeal_id=appeal_id
    )


async def list_admin_appeals(
    db: AsyncSession,
    *,
    position: str,
    department: str | None,
    college: str | None,
) -> list[StandingAppealRead]:
    return await service.list_admin_appeals(
        db, position=position, department=department, college=college
    )


async def get_admin_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    position: str,
    department: str | None,
    college: str | None,
) -> StandingAppealRead:
    return await service.get_admin_appeal(
        db,
        appeal_id=appeal_id,
        position=position,
        department=department,
        college=college,
    )


async def decide_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    decision: str,
    remarks: str | None,
    reviewer_id: uuid.UUID,
    position: str,
    department: str | None,
    college: str | None,
    client_ip: str | None = None,
) -> StandingAppealRead:
    return await service.decide_appeal(
        db,
        appeal_id=appeal_id,
        decision=decision,
        remarks=remarks,
        reviewer_id=reviewer_id,
        position=position,
        department=department,
        college=college,
        client_ip=client_ip,
    )


async def standing_report_counts(
    db: AsyncSession,
    *,
    term_id: uuid.UUID,
    program_code: str | None = None,
    department: str | None = None,
    college: str | None = None,
) -> list[tuple[str, str, int, str, int]]:
    return await service.standing_report_counts(
        db,
        term_id=term_id,
        program_code=program_code,
        department=department,
        college=college,
    )
