"""SQL persistence for the records requests domain (US-FORM-005)."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.records_requests import RecordsRequest
from cbpupsis_shared.domains.records_requests.constants import (
    STATE_ISSUED,
    TYPE_HONORABLE_DISMISSAL,
)


def stage_create(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    request_type: str,
    purpose: str,
) -> RecordsRequest:
    """Stage a new records request; executed on the service's commit::

    INSERT INTO records_requests (id, student_id, request_type, purpose, state)
    VALUES (:id, :student_id, :request_type, :purpose, 'PENDING_CLEARANCE')
    """
    row = RecordsRequest(
        student_id=student_id,
        request_type=request_type,
        purpose=purpose,
    )
    db.add(row)
    return row


async def get_by_id(
    db: AsyncSession,
    request_id: uuid.UUID,
    *,
    lock: bool = False,
) -> RecordsRequest | None:
    """Fetch a single records request by ID, optionally row-locked.

    SQL::

        SELECT * FROM records_requests
        WHERE id = :request_id
        [FOR UPDATE]
    """
    stmt = select(RecordsRequest).where(RecordsRequest.id == request_id)
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def list_by_student(
    db: AsyncSession,
    student_id: uuid.UUID,
) -> list[RecordsRequest]:
    """List records requests filed by one student, newest first.

    SQL::

        SELECT * FROM records_requests
        WHERE student_id = :student_id
        ORDER BY created_at DESC, id DESC
    """
    stmt = (
        select(RecordsRequest)
        .where(RecordsRequest.student_id == student_id)
        .order_by(RecordsRequest.created_at.desc(), RecordsRequest.id.desc())
    )
    return list((await db.scalars(stmt)).all())


async def list_for_students(
    db: AsyncSession,
    student_ids: Collection[uuid.UUID] | None = None,
) -> list[RecordsRequest]:
    """List records requests across all students or a scoped student set.

    SQL::

        SELECT * FROM records_requests
        [WHERE student_id IN (:student_ids)]
        ORDER BY created_at DESC, id DESC
    """
    stmt = select(RecordsRequest)
    if student_ids is not None:
        ids = list(student_ids)
        if not ids:
            return []
        stmt = stmt.where(RecordsRequest.student_id.in_(ids))
    stmt = stmt.order_by(RecordsRequest.created_at.desc(), RecordsRequest.id.desc())
    return list((await db.scalars(stmt)).all())


async def get_issued_by_verification_hash(
    db: AsyncSession,
    code_hash: str,
) -> RecordsRequest | None:
    """Look up an issued records request by its SHA-256 verification code hash.

    SQL::

        SELECT * FROM records_requests
        WHERE verification_code_hash = :code_hash
          AND state = 'ISSUED'
    """
    stmt = select(RecordsRequest).where(
        RecordsRequest.verification_code_hash == code_hash,
        RecordsRequest.state == STATE_ISSUED,
    )
    return await db.scalar(stmt)


async def has_issued_honorable_dismissal(
    db: AsyncSession,
    student_id: uuid.UUID,
) -> bool:
    """Return whether a student has an issued Certificate of Honorable Dismissal.

    SQL::

        SELECT id FROM records_requests
        WHERE student_id = :student_id
          AND request_type = 'HONORABLE_DISMISSAL'
          AND state = 'ISSUED'
        LIMIT 1
    """
    stmt = (
        select(RecordsRequest.id)
        .where(
            RecordsRequest.student_id == student_id,
            RecordsRequest.request_type == TYPE_HONORABLE_DISMISSAL,
            RecordsRequest.state == STATE_ISSUED,
        )
        .limit(1)
    )
    return (await db.scalar(stmt)) is not None
