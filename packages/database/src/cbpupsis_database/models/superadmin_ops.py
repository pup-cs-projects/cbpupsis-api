"""SQLAlchemy models owned by the Superadmin operations domain."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from cbpupsis_database.base import Base, UUIDMixin


class SystemBackup(UUIDMixin, Base):
    """Database backup archives with dual-custody approval for restore."""

    __tablename__ = "system_backups"

    backup_type: Mapped[str] = mapped_column(String(20))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    status: Mapped[str] = mapped_column(String(30))
    integrity_status: Mapped[str] = mapped_column(
        String(30), default="unverified", server_default="unverified"
    )
    storage_location: Mapped[str] = mapped_column(Text)
    initiated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    requested_restore_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    approved_restore_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    restore_status: Mapped[str | None] = mapped_column(String(30), default=None)
    restore_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    restore_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    #: When the restore job began writing (status ``running``).
    restore_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    #: Percent done, 0 to 100, for the status endpoint.
    restore_progress: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    #: Why a restore failed, as an error code; never a raw message, which can
    #: carry a connection string.
    restore_error: Mapped[str | None] = mapped_column(String(64), default=None)
    #: Where the restore wrote, as ``host/database`` without credentials.
    restore_target: Mapped[str | None] = mapped_column(String(255), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class BackupJobRun(UUIDMixin, Base):
    """One backup or restore job, identified by its run key.

    The unique run key is what makes a retried job a no-op: the daily backup is
    ``backup-YYYY-MM-DD`` (Manila date) and a restore is ``restore-<backup id>``.
    """

    __tablename__ = "backup_job_runs"

    run_key: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(
        String(20), default="running", server_default="running"
    )
    backup_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("system_backups.id", ondelete="SET NULL"), default=None
    )
    error: Mapped[str | None] = mapped_column(String(255), default=None)
    #: Set once the failure alert is staged, so a retried failure alerts once.
    alerted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    __table_args__ = (Index("idx_fk_backup_job_runs_backup_id", "backup_id"),)
