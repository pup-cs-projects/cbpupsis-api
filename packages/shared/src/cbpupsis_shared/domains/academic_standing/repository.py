"""Data access for academic standing records and standing appeals."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.academic_standing import (
    AcademicStandingAppeal,
    AcademicStandingRecord,
)
from cbpupsis_shared.domains.academic_standing.constants import (
    APPEAL_STATE_GRANTED,
    APPEAL_STATE_PENDING,
)


async def get_latest_standing(
    db: AsyncSession, student_id: uuid.UUID
) -> AcademicStandingRecord | None:
    """Return the most recently computed standing record for a student.

    SQL::

        SELECT * FROM academic_standing
        WHERE student_id = :student_id
        ORDER BY computed_at DESC, id DESC
        LIMIT 1;
    """
    return await db.scalar(
        select(AcademicStandingRecord)
        .where(AcademicStandingRecord.student_id == student_id)
        .order_by(
            AcademicStandingRecord.computed_at.desc(),
            AcademicStandingRecord.id.desc(),
        )
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def get_standing_for_term(
    db: AsyncSession, student_id: uuid.UUID, term_id: uuid.UUID
) -> AcademicStandingRecord | None:
    """Return the stored standing record for one student and term.

    SQL::

        SELECT * FROM academic_standing
        WHERE student_id = :student_id AND academic_term_id = :term_id
        LIMIT 1;
    """
    return await db.scalar(
        select(AcademicStandingRecord)
        .where(
            AcademicStandingRecord.student_id == student_id,
            AcademicStandingRecord.academic_term_id == term_id,
        )
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def list_student_standings(
    db: AsyncSession, student_id: uuid.UUID
) -> list[AcademicStandingRecord]:
    """Return all stored standing records for one student.

    SQL::

        SELECT * FROM academic_standing
        WHERE student_id = :student_id
        ORDER BY computed_at DESC, id DESC;
    """
    return list(
        await db.scalars(
            select(AcademicStandingRecord)
            .where(AcademicStandingRecord.student_id == student_id)
            .order_by(
                AcademicStandingRecord.computed_at.desc(),
                AcademicStandingRecord.id.desc(),
            )
            .execution_options(populate_existing=True)
        )
    )


async def list_standings_for_term(
    db: AsyncSession, term_id: uuid.UUID
) -> list[AcademicStandingRecord]:
    """Return all stored standing records for one academic term.

    SQL::

        SELECT * FROM academic_standing
        WHERE academic_term_id = :term_id;
    """
    return list(
        await db.scalars(
            select(AcademicStandingRecord)
            .where(AcademicStandingRecord.academic_term_id == term_id)
            .execution_options(populate_existing=True)
        )
    )


async def list_standings_for_students_in_terms(
    db: AsyncSession,
    student_ids: Collection[uuid.UUID],
    term_ids: Collection[uuid.UUID],
) -> list[AcademicStandingRecord]:
    """Read standing rows for a student cohort across prior terms in chunks.

    SQL::

        SELECT * FROM academic_standing
        WHERE academic_term_id IN (:term_ids)
          AND student_id IN (:student_ids);
    """
    students = list(student_ids)
    terms = list(term_ids)
    if not students or not terms:
        return []
    rows: list[AcademicStandingRecord] = []
    chunk_size = 500
    for start in range(0, len(students), chunk_size):
        chunk = students[start : start + chunk_size]
        result = await db.scalars(
            select(AcademicStandingRecord)
            .where(
                AcademicStandingRecord.academic_term_id.in_(terms),
                AcademicStandingRecord.student_id.in_(chunk),
            )
            .execution_options(populate_existing=True)
        )
        rows.extend(result)
    return rows


def stage_standing(
    db: AsyncSession,
    *,
    id: uuid.UUID,
    student_id: uuid.UUID,
    academic_term_id: uuid.UUID,
    standing: str,
    unit_reduction: int,
    deficiency_percentage: Decimal,
    consequence: str,
    computed_at: datetime,
) -> AcademicStandingRecord:
    """Stage a new AcademicStandingRecord row on the caller's session.

    On the caller's flush or commit::

        INSERT INTO academic_standing
            (id, student_id, academic_term_id, standing, unit_reduction,
             deficiency_percentage, consequence, computed_at)
        VALUES (:id, :student_id, :academic_term_id, :standing, :unit_reduction,
                :deficiency_percentage, :consequence, :computed_at);
    """
    row = AcademicStandingRecord(
        id=id,
        student_id=student_id,
        academic_term_id=academic_term_id,
        standing=standing,
        unit_reduction=unit_reduction,
        deficiency_percentage=deficiency_percentage,
        consequence=consequence,
        computed_at=computed_at,
    )
    db.add(row)
    return row


async def get_open_appeal(
    db: AsyncSession, student_id: uuid.UUID, term_id: uuid.UUID
) -> AcademicStandingAppeal | None:
    """Return an existing PENDING_REVIEW standing appeal for student and term.

    SQL::

        SELECT * FROM academic_standing_appeals
        WHERE student_id = :student_id
          AND academic_term_id = :term_id
          AND status = 'PENDING_REVIEW'
        LIMIT 1;
    """
    return await db.scalar(
        select(AcademicStandingAppeal)
        .where(
            AcademicStandingAppeal.student_id == student_id,
            AcademicStandingAppeal.academic_term_id == term_id,
            AcademicStandingAppeal.status == APPEAL_STATE_PENDING,
        )
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def get_granted_appeal(
    db: AsyncSession, student_id: uuid.UUID, term_id: uuid.UUID
) -> AcademicStandingAppeal | None:
    """Return a GRANTED standing appeal for student and term, if any.

    SQL::

        SELECT * FROM academic_standing_appeals
        WHERE student_id = :student_id
          AND academic_term_id = :term_id
          AND status = 'GRANTED'
        LIMIT 1;
    """
    return await db.scalar(
        select(AcademicStandingAppeal)
        .where(
            AcademicStandingAppeal.student_id == student_id,
            AcademicStandingAppeal.academic_term_id == term_id,
            AcademicStandingAppeal.status == APPEAL_STATE_GRANTED,
        )
        .limit(1)
    )


def add_appeal(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    academic_term_id: uuid.UUID,
    current_standing: str,
    appeal_reason: str,
    details: str,
    supporting_doc_url: str | None,
    status: str,
    created_at: datetime,
) -> AcademicStandingAppeal:
    """Stage a new AcademicStandingAppeal row on the caller's session.

    On the caller's flush or commit::

        INSERT INTO academic_standing_appeals
            (id, student_id, academic_term_id, current_standing, appeal_reason,
             details, supporting_doc_url, status, created_at)
        VALUES (:id, :student_id, :academic_term_id, :current_standing,
                :appeal_reason, :details, :supporting_doc_url, :status,
                :created_at);
    """
    row = AcademicStandingAppeal(
        student_id=student_id,
        academic_term_id=academic_term_id,
        current_standing=current_standing,
        appeal_reason=appeal_reason,
        details=details,
        supporting_doc_url=supporting_doc_url,
        status=status,
        created_at=created_at,
    )
    db.add(row)
    return row


async def get_appeal(
    db: AsyncSession, appeal_id: uuid.UUID, *, lock: bool = False
) -> AcademicStandingAppeal | None:
    """Return one standing appeal by id, optionally locked for update.

    SQL::

        SELECT * FROM academic_standing_appeals
        WHERE id = :appeal_id [FOR UPDATE];
    """
    stmt = (
        select(AcademicStandingAppeal)
        .where(AcademicStandingAppeal.id == appeal_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def list_student_appeals(
    db: AsyncSession, student_id: uuid.UUID
) -> list[AcademicStandingAppeal]:
    """Return all standing appeals filed by ``student_id``, newest first.

    SQL::

        SELECT * FROM academic_standing_appeals
        WHERE student_id = :student_id
        ORDER BY created_at DESC, id DESC;
    """
    return list(
        await db.scalars(
            select(AcademicStandingAppeal)
            .where(AcademicStandingAppeal.student_id == student_id)
            .order_by(
                AcademicStandingAppeal.created_at.desc(),
                AcademicStandingAppeal.id.desc(),
            )
            .execution_options(populate_existing=True)
        )
    )


async def list_all_appeals(db: AsyncSession) -> list[AcademicStandingAppeal]:
    """Return all standing appeals ordered newest first for service scoping.

    SQL::

        SELECT * FROM academic_standing_appeals
        ORDER BY created_at DESC, id DESC;
    """
    return list(
        await db.scalars(
            select(AcademicStandingAppeal)
            .order_by(
                AcademicStandingAppeal.created_at.desc(),
                AcademicStandingAppeal.id.desc(),
            )
            .execution_options(populate_existing=True)
        )
    )
