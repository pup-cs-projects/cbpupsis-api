"""Locked persistence access for restore authorization."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.superadmin_ops import BackupJobRun, SystemBackup


async def lock_backup(db: AsyncSession, backup_id: uuid.UUID) -> SystemBackup | None:
    """Lock the addressed backup, refreshing cached state.

    SQL::

        SELECT * FROM system_backups WHERE id=:backup_id FOR UPDATE
    """
    return await db.scalar(
        select(SystemBackup)
        .where(SystemBackup.id == backup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def update_backup(backup: SystemBackup, **fields: object) -> SystemBackup:
    """Stage restore-state changes on a locked backup row.

    On commit, using the supplied fields::

        UPDATE system_backups SET restore_status = :restore_status, ...
        WHERE id = :id
    """
    for name, value in fields.items():
        setattr(backup, name, value)
    return backup


async def list_backups(db: AsyncSession) -> list[SystemBackup]:
    """Return every kept backup, newest first.

    SQL::

        SELECT * FROM system_backups ORDER BY created_at DESC, id
    """
    return list(
        await db.scalars(
            select(SystemBackup).order_by(
                SystemBackup.created_at.desc(), SystemBackup.id
            )
        )
    )


async def get_backup(db: AsyncSession, backup_id: uuid.UUID) -> SystemBackup | None:
    """Read one backup without locking it, refreshing cached state.

    SQL::

        SELECT * FROM system_backups WHERE id = :backup_id
    """
    return await db.scalar(
        select(SystemBackup)
        .where(SystemBackup.id == backup_id)
        .execution_options(populate_existing=True)
    )


def add_backup(db: AsyncSession, **fields: object) -> SystemBackup:
    """Stage a new backup row.

    On the caller's flush or commit::

        INSERT INTO system_backups (id, backup_type, byte_size, checksum_sha256,
                                    status, integrity_status, storage_location,
                                    completed_at)
        VALUES (:id, :backup_type, :byte_size, :checksum_sha256, :status,
                :integrity_status, :storage_location, :completed_at)
    """
    backup = SystemBackup(**fields)
    db.add(backup)
    return backup


async def list_expired_backups(
    db: AsyncSession, *, created_before: datetime, keep_statuses: tuple[str, ...]
) -> list[SystemBackup]:
    """Lock the backups past retention whose restore is not in flight.

    SQL::

        SELECT * FROM system_backups
        WHERE created_at < :created_before
          AND (restore_status IS NULL OR restore_status NOT IN :keep_statuses)
        ORDER BY created_at
        FOR UPDATE
    """
    return list(
        await db.scalars(
            select(SystemBackup)
            .where(
                SystemBackup.created_at < created_before,
                SystemBackup.restore_status.is_(None)
                | SystemBackup.restore_status.not_in(keep_statuses),
            )
            .order_by(SystemBackup.created_at)
            .with_for_update()
        )
    )


async def delete_backup(db: AsyncSession, backup: SystemBackup) -> None:
    """Stage the removal of one backup row.

    On the caller's flush or commit::

        DELETE FROM system_backups WHERE id = :id
    """
    await db.delete(backup)


async def list_backup_ids_with_restore_status(
    db: AsyncSession, status: str
) -> list[uuid.UUID]:
    """Return the backups whose restore is in ``status``, oldest request first.

    SQL::

        SELECT id FROM system_backups WHERE restore_status = :status
        ORDER BY restore_requested_at
    """
    return list(
        await db.scalars(
            select(SystemBackup.id)
            .where(SystemBackup.restore_status == status)
            .order_by(SystemBackup.restore_requested_at)
        )
    )


async def get_job_run(db: AsyncSession, run_key: str) -> BackupJobRun | None:
    """Read a backup or restore job marker by run key, refreshing cached state.

    SQL::

        SELECT * FROM backup_job_runs WHERE run_key = :run_key
    """
    return await db.scalar(
        select(BackupJobRun)
        .where(BackupJobRun.run_key == run_key)
        .execution_options(populate_existing=True)
    )


def stage_job_run(
    db: AsyncSession,
    *,
    run_key: str,
    kind: str,
    started_at: datetime,
    backup_id: uuid.UUID | None = None,
) -> BackupJobRun:
    """Stage the unique marker that makes a job replay-safe.

    On the caller's flush or commit::

        INSERT INTO backup_job_runs (id, run_key, kind, status, backup_id,
                                     started_at)
        VALUES (:id, :run_key, :kind, 'running', :backup_id, :started_at)
    """
    run = BackupJobRun(
        run_key=run_key,
        kind=kind,
        status="running",
        backup_id=backup_id,
        started_at=started_at,
    )
    db.add(run)
    return run


def update_job_run(run: BackupJobRun, **fields: object) -> BackupJobRun:
    """Stage changes to a job marker.

    On commit, using the supplied fields::

        UPDATE backup_job_runs SET status = :status, ... WHERE id = :id
    """
    for name, value in fields.items():
        setattr(run, name, value)
    return run
