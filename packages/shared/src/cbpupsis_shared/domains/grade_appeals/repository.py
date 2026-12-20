"""Grade-appeal-owned SQL. Returns ORM rows and raises nothing."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.grade_appeals import GradeAppeal


def stage_appeal(db: AsyncSession, **values) -> GradeAppeal:
    """Stage one new appeal row.

    On the caller's flush or commit::

        INSERT INTO grade_appeals (id, student_id, section_id, grade_id, ...)
        VALUES (:id, :student_id, :section_id, :grade_id, ...);
    """
    row = GradeAppeal(**values)
    db.add(row)
    return row


async def get_appeal(
    db: AsyncSession, appeal_id: uuid.UUID, *, lock: bool = False
) -> GradeAppeal | None:
    """Return one appeal by id, optionally locked for a decision.

    SQL::

        SELECT * FROM grade_appeals WHERE id = :appeal_id [FOR UPDATE];
    """
    stmt = (
        select(GradeAppeal)
        .where(GradeAppeal.id == appeal_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def get_evidence_content(db: AsyncSession, appeal_id: uuid.UUID) -> bytes | None:
    """Return the stored evidence bytes, which every other read leaves unloaded.

    SQL::

        SELECT evidence_content FROM grade_appeals WHERE id = :appeal_id;
    """
    return await db.scalar(
        select(GradeAppeal.evidence_content).where(GradeAppeal.id == appeal_id)
    )


async def get_open_appeal_for_grade(
    db: AsyncSession, grade_id: uuid.UUID, open_statuses: Collection[str]
) -> GradeAppeal | None:
    """Return the open appeal on one grade, if any.

    SQL::

        SELECT * FROM grade_appeals
        WHERE grade_id = :grade_id AND status IN (:open_statuses)
        LIMIT 1;
    """
    return await db.scalar(
        select(GradeAppeal)
        .where(
            GradeAppeal.grade_id == grade_id,
            GradeAppeal.status.in_(tuple(open_statuses)),
        )
        .limit(1)
    )


async def appeal_page(
    db: AsyncSession,
    *,
    faculty_id: uuid.UUID | None = None,
    escalated_only: bool = False,
    department: str | None = None,
    college: str | None = None,
    limit: int,
    offset: int,
) -> tuple[list[GradeAppeal], int]:
    """Return one page of appeals, newest first, and the total that match.

    SQL::

        SELECT * FROM grade_appeals
        WHERE [faculty_id = :faculty_id]
          [AND escalated_at IS NOT NULL]
          [AND department = :department]
          [AND college = :college]
        ORDER BY created_at DESC, id DESC
        LIMIT :limit OFFSET :offset;

        SELECT count(*) FROM grade_appeals WHERE <same filters>;
    """
    filters = []
    if faculty_id is not None:
        filters.append(GradeAppeal.faculty_id == faculty_id)
    if escalated_only:
        filters.append(GradeAppeal.escalated_at.is_not(None))
    if department is not None:
        filters.append(GradeAppeal.department == department)
    if college is not None:
        filters.append(GradeAppeal.college == college)
    rows = list(
        await db.scalars(
            select(GradeAppeal)
            .where(*filters)
            .order_by(GradeAppeal.created_at.desc(), GradeAppeal.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    total = await db.scalar(
        select(func.count()).select_from(GradeAppeal).where(*filters)
    )
    return rows, int(total or 0)


async def list_overdue_pending_for_update(
    db: AsyncSession, *, status: str, filed_before: datetime
) -> list[GradeAppeal]:
    """Lock the appeals still at ``status`` that were filed before the cutoff.

    SQL::

        SELECT * FROM grade_appeals
        WHERE status = :status AND created_at < :filed_before
        ORDER BY created_at, id
        FOR UPDATE SKIP LOCKED;
    """
    return list(
        await db.scalars(
            select(GradeAppeal)
            .where(
                GradeAppeal.status == status,
                GradeAppeal.created_at < filed_before,
            )
            .order_by(GradeAppeal.created_at, GradeAppeal.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )


async def list_student_appeals(
    db: AsyncSession, student_id: uuid.UUID
) -> list[GradeAppeal]:
    """Every appeal one student filed, newest first.

    SQL::

        SELECT * FROM grade_appeals WHERE student_id = :student_id
        ORDER BY created_at DESC, id DESC;
    """
    return list(
        await db.scalars(
            select(GradeAppeal)
            .where(GradeAppeal.student_id == student_id)
            .order_by(GradeAppeal.created_at.desc(), GradeAppeal.id.desc())
        )
    )
