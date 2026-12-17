"""Data access for the audit domain. Append and read only, by design.

There is no ``update_*`` or ``delete_*`` here and there should never be one: an
audit trail the application can rewrite is not evidence. Retention is a
retention job's business (a scheduled bulk delete by age), not an operation the
API exposes.

Transactions belong to the service, as everywhere else in this codebase.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Row, Select, func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.audit import AuditEntry, AuthAuditLog


def add_entry(
    db: AsyncSession,
    action: str,
    occurred_at: datetime,
    actor_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    payload: dict[str, Any] | None = None,
    prior_state: dict[str, Any] | None = None,
    new_state: dict[str, Any] | None = None,
) -> AuditEntry:
    """Stage one audit entry on the session and return it.

    Synchronous because ``Session.add`` does not touch the database — the INSERT
    happens when the service commits.

    Emits no SQL here. On the service's commit::

        INSERT INTO audit_entries (action, actor_id, target_type, target_id,
                                   payload, prior_state, new_state,
                                   occurred_at, id)
        VALUES (:action, :actor_id::UUID, :target_type, :target_id,
                :payload, :prior_state, :new_state, :occurred_at, :id::UUID)
    """
    entry = AuditEntry(
        action=action,
        actor_id=actor_id,
        target_type=target_type,
        target_id=target_id,
        payload=payload or {},
        prior_state=prior_state,
        new_state=new_state,
        occurred_at=occurred_at,
    )
    db.add(entry)
    return entry


async def list_entries(
    db: AsyncSession,
    limit: int,
    offset: int,
    action: str | None = None,
    actor_id: uuid.UUID | None = None,
    target_id: str | None = None,
) -> tuple[list[AuditEntry], int]:
    """Return one page of audit entries, newest first, and the total count.

    Ordered by ``occurred_at`` with ``id`` as a unique tiebreaker: entries
    written in the same transaction can share a timestamp, and without the
    second key adjacent pages could repeat or skip one.

    Two statements. Each predicate below is present only when the corresponding
    argument is not ``None``; with no filters the query has no WHERE clause.

    SQL::

        -- 1. total matching rows, before limit/offset
        SELECT count(*) AS count_1
        FROM (SELECT audit_entries.action AS action,
                     audit_entries.actor_id AS actor_id,
                     audit_entries.target_type AS target_type,
                     audit_entries.target_id AS target_id,
                     audit_entries.payload AS payload,
                     audit_entries.occurred_at AS occurred_at,
                     audit_entries.id AS id
              FROM audit_entries
              WHERE audit_entries.action = :action_1
                AND audit_entries.actor_id = :actor_id_1::UUID
                AND audit_entries.target_id = :target_id_1) AS anon_1

        -- 2. the page itself
        SELECT audit_entries.action, audit_entries.actor_id,
               audit_entries.target_type, audit_entries.target_id,
               audit_entries.payload, audit_entries.occurred_at,
               audit_entries.id
        FROM audit_entries
        WHERE audit_entries.action = :action_1
          AND audit_entries.actor_id = :actor_id_1::UUID
          AND audit_entries.target_id = :target_id_1
        ORDER BY audit_entries.occurred_at DESC, audit_entries.id DESC
        LIMIT :param_1 OFFSET :param_2
    """
    query = select(AuditEntry)
    if action is not None:
        query = query.where(AuditEntry.action == action)
    if actor_id is not None:
        query = query.where(AuditEntry.actor_id == actor_id)
    if target_id is not None:
        query = query.where(AuditEntry.target_id == target_id)

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    result = await db.execute(
        query.order_by(AuditEntry.occurred_at.desc(), AuditEntry.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all()), total or 0


def add_sign_in_attempt(
    db: AsyncSession,
    *,
    attempted_id: str,
    user_id: uuid.UUID | None,
    ip_address: str | None,
    user_agent: str | None,
    success: bool,
    failure_reason: str | None,
    mfa_used: bool,
    occurred_at: datetime,
) -> AuthAuditLog:
    """Stage one sign-in attempt on the append-only ledger.

    On the service's commit::

        INSERT INTO auth_audit_logs (id, user_id, attempted_id, ip_address,
                                     user_agent, success, failure_reason,
                                     is_suspicious, mfa_used, created_at)
        VALUES (:id, :user_id, :attempted_id, :ip_address, :user_agent,
                :success, :failure_reason, false, :mfa_used, :occurred_at)
    """
    entry = AuthAuditLog(
        id=uuid.uuid4(),
        user_id=user_id,
        attempted_id=attempted_id,
        ip_address=ip_address,
        user_agent=user_agent,
        success=success,
        failure_reason=failure_reason,
        is_suspicious=False,
        mfa_used=mfa_used,
        created_at=occurred_at,
    )
    db.add(entry)
    return entry


async def list_sign_in_attempts(
    db: AsyncSession, limit: int, offset: int
) -> tuple[list[AuthAuditLog], int]:
    """Return one page of sign-in attempts, newest first, and the total count.

    SQL::

        SELECT count(*) FROM auth_audit_logs;

        SELECT * FROM auth_audit_logs
        ORDER BY auth_audit_logs.created_at DESC, auth_audit_logs.id DESC
        LIMIT :limit OFFSET :offset
    """
    total = await db.scalar(select(func.count()).select_from(AuthAuditLog))
    result = await db.execute(
        select(AuthAuditLog)
        .order_by(AuthAuditLog.created_at.desc(), AuthAuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all()), total or 0


def _newest_of_either(
    columns: tuple[Any, ...],
    time_column: Any,
    first: ColumnElement[bool],
    second: ColumnElement[bool],
    limit: int,
) -> Select[Any]:
    """Merge the newest ``limit`` rows of two predicates in one statement.

    ``WHERE a OR b ORDER BY t DESC LIMIT n`` makes the planner read every row
    matching either side and sort them (or, with no usable index, scan the
    whole table, which is what the dashboard load test caught on
    ``auth_audit_logs``). Two branches that each walk their own
    ``(key, time)`` index and stop after ``n`` rows read at most ``2n`` rows
    however long the history grows. A row matching both sides comes back
    twice; callers drop the repeat by id.
    """
    branches = [
        select(*columns).where(cond).order_by(time_column.desc()).limit(limit)
        for cond in (first, second)
    ]
    merged = union_all(*(select(b.subquery()) for b in branches)).subquery()
    return select(merged).order_by(merged.c[time_column.key].desc())


def _first_per_id(rows: Sequence[Row[Any]], limit: int) -> list[Row[Any]]:
    seen: set[uuid.UUID] = set()
    unique: list[Row[Any]] = []
    for row in rows:
        if row.id in seen:
            continue
        seen.add(row.id)
        unique.append(row)
    return unique[:limit]


async def list_student_auth_events(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    student_number: str,
    limit: int = 10,
) -> list[Row[Any]]:
    """Return a student's newest sign-in attempts: only the columns shown.

    Uses ``ix_auth_audit_logs_user_created`` and
    ``ix_auth_audit_logs_attempted_created`` (s6_dashboard_activity_idx).

    SQL::

        SELECT u.id, u.success, u.failure_reason, u.created_at FROM (
            (SELECT id, success, failure_reason, created_at
             FROM auth_audit_logs WHERE user_id = :user_id
             ORDER BY created_at DESC LIMIT :limit)
            UNION ALL
            (SELECT id, success, failure_reason, created_at
             FROM auth_audit_logs WHERE attempted_id = :student_number
             ORDER BY created_at DESC LIMIT :limit)
        ) AS u
        ORDER BY u.created_at DESC
    """
    stmt = _newest_of_either(
        (
            AuthAuditLog.id,
            AuthAuditLog.success,
            AuthAuditLog.failure_reason,
            AuthAuditLog.created_at,
        ),
        AuthAuditLog.created_at,
        AuthAuditLog.user_id == user_id,
        AuthAuditLog.attempted_id == student_number,
        limit,
    )
    return _first_per_id((await db.execute(stmt)).all(), limit)


async def list_student_audit_entries(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    limit: int = 10,
) -> list[Row[Any]]:
    """Return a student's newest audit entries as actor or target.

    Only the columns the activity feed reads: the state snapshots stay unread.
    Uses ``ix_audit_actor_time`` and ``ix_audit_entries_target_id``.

    SQL::

        SELECT u.id, u.action, u.payload, u.occurred_at FROM (
            (SELECT id, action, payload, occurred_at FROM audit_entries
             WHERE actor_id = :user_id ORDER BY occurred_at DESC LIMIT :limit)
            UNION ALL
            (SELECT id, action, payload, occurred_at FROM audit_entries
             WHERE target_id = :target_id ORDER BY occurred_at DESC LIMIT :limit)
        ) AS u
        ORDER BY u.occurred_at DESC
    """
    stmt = _newest_of_either(
        (
            AuditEntry.id,
            AuditEntry.action,
            AuditEntry.payload,
            AuditEntry.occurred_at,
        ),
        AuditEntry.occurred_at,
        AuditEntry.actor_id == user_id,
        AuditEntry.target_id == str(user_id),
        limit,
    )
    return _first_per_id((await db.execute(stmt)).all(), limit)
