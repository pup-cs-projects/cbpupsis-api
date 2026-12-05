"""Data access for shift_requests. Transactions belong to the service."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.shift_requests import ShiftRequest
from cbpupsis_shared.domains.shift_requests.constants import (
    OPEN_STATES,
    STATE_PENDING_RELEASE,
)


def add_shift_request(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    current_program_id: uuid.UUID,
    target_program_id: uuid.UUID,
    previous_curriculum_id: uuid.UUID | None,
    reason: str,
) -> ShiftRequest:
    """Stage a new shift request in ``PENDING_RELEASE``.

    SQL::

        INSERT INTO shift_requests (
            id, student_id, current_program_id, target_program_id,
            previous_curriculum_id, reason, state
        )
        VALUES (
            :id, :student_id, :current_program_id, :target_program_id,
            :previous_curriculum_id, :reason, 'PENDING_RELEASE'
        )
    """
    row = ShiftRequest(
        student_id=student_id,
        current_program_id=current_program_id,
        target_program_id=target_program_id,
        previous_curriculum_id=previous_curriculum_id,
        reason=reason,
        state=STATE_PENDING_RELEASE,
    )
    db.add(row)
    return row


async def get_open_shift_request_for_student(
    db: AsyncSession, student_id: uuid.UUID
) -> ShiftRequest | None:
    """Return an active non-terminal shift request for ``student_id``, or ``None``.

    SQL::

        SELECT * FROM shift_requests
        WHERE student_id = :student_id
          AND state IN ('PENDING_RELEASE', 'PENDING_ACCEPTANCE', 'PENDING_REGISTRAR')
        LIMIT 1
    """
    return await db.scalar(
        select(ShiftRequest)
        .where(
            ShiftRequest.student_id == student_id,
            ShiftRequest.state.in_(OPEN_STATES),
        )
        .limit(1)
    )


async def get_shift_request(
    db: AsyncSession, request_id: uuid.UUID, *, for_update: bool = False
) -> ShiftRequest | None:
    """Return a shift request by ID, optionally taking a row lock.

    SQL::

        SELECT * FROM shift_requests WHERE id = :request_id [FOR UPDATE]
    """
    stmt = select(ShiftRequest).where(ShiftRequest.id == request_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def list_student_shift_requests(
    db: AsyncSession, student_id: uuid.UUID
) -> list[ShiftRequest]:
    """List a student's own shift requests, newest first.

    SQL::

        SELECT * FROM shift_requests
        WHERE student_id = :student_id
        ORDER BY created_at DESC, id DESC
    """
    return list(
        await db.scalars(
            select(ShiftRequest)
            .where(ShiftRequest.student_id == student_id)
            .order_by(ShiftRequest.created_at.desc(), ShiftRequest.id.desc())
        )
    )


async def list_shift_requests(
    db: AsyncSession,
    *,
    program_ids: Collection[uuid.UUID] | None = None,
) -> list[ShiftRequest]:
    """List shift requests, optionally restricted to programs leaving or entering.

    ``program_ids=None`` returns all requests (Registrar scope). An empty
    collection returns no rows.

    SQL::

        SELECT * FROM shift_requests
        [WHERE current_program_id IN (:program_ids)
            OR target_program_id IN (:program_ids)]
        ORDER BY created_at DESC, id DESC
    """
    stmt = select(ShiftRequest).order_by(
        ShiftRequest.created_at.desc(), ShiftRequest.id.desc()
    )
    if program_ids is not None:
        ids = list(program_ids)
        if not ids:
            return []
        stmt = stmt.where(
            or_(
                ShiftRequest.current_program_id.in_(ids),
                ShiftRequest.target_program_id.in_(ids),
            )
        )
    return list(await db.scalars(stmt))
