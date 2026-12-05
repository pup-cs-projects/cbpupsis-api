"""Execute privileged operations and their audit obligations atomically."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.superadmin_ops import repository, trigger
from cbpupsis_api_admin.domains.superadmin_ops.constants import (
    BACKUP_COMPLETED,
    BACKUP_FAILED_EVENT,
    BACKUP_TYPE_SCHEDULED,
    INTEGRITY_MISMATCH,
    INTEGRITY_VERIFIED,
    JOB_BACKUP,
    JOB_FAILED,
    JOB_RESTORE,
    JOB_RUNNING,
    JOB_SUCCEEDED,
    RESTORE_APPROVED,
    RESTORE_FAILED,
    RESTORE_FINISHED_ACTION,
    RESTORE_RUNNING,
    RESTORE_SUCCEEDED,
)
from cbpupsis_api_admin.domains.superadmin_ops.exceptions import (
    BackupChecksumMismatchError,
    BackupNotFoundError,
    BackupToolError,
    DualAuthSameActorError,
    OverrideJustificationRequiredError,
    RestoreAlreadyRequestedError,
    RestoreNotPendingError,
    RestoreNotRequestedError,
    RestoreTargetForbiddenError,
    UnknownOverrideRuleError,
)
from cbpupsis_api_admin.domains.superadmin_ops.schemas import (
    BackupJobResult,
    BackupList,
    BackupRead,
    OverrideRequest,
    OverrideResult,
    RestoreJobResult,
    RestoreProgress,
    RestoreRequestRead,
    RestoreStatusRead,
)
from cbpupsis_api_admin.domains.superadmin_ops.storage import (
    BackupStorage,
    require_storage,
)
from cbpupsis_core.config import settings
from cbpupsis_core.events import Event
from cbpupsis_database.models.superadmin_ops import SystemBackup
from cbpupsis_shared.domains.audit import client as audit_client
from cbpupsis_shared.domains.auth import client as auth_client
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import SUPERADMIN_GROUP
from cbpupsis_shared.domains.users import client as users_client
from cbpupsis_shared.outbox import publish_transactional

logger = logging.getLogger(__name__)

MANILA = ZoneInfo("Asia/Manila")

#: A restore's progress once its file has passed the SHA-256 check. A storage
#: adapter reports it (``on_progress``) after verifying and before writing, so
#: a failed restore's audit row can say whether the checksum was checked.
CHECKSUM_VERIFIED_PROGRESS = 40

#: A daily backup still ``running`` after this long is taken to have crashed,
#: so a retry may run it again instead of skipping it forever.
STALE_BACKUP_RUN = timedelta(hours=1)

# Adding a rule is explicit; arbitrary paths or service names are never dispatched.
OVERRIDE_RULES = MappingProxyType(
    {"users.deactivate_admin": users_client.stage_admin_deactivation_override}
)


async def _audit_and_commit(db: AsyncSession, **entry: Any) -> None:
    """Stage the audit row and commit with the change, or roll both back."""
    try:
        audit_client.stage(db, **entry)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


async def execute_override(
    db: AsyncSession, *, actor_id: uuid.UUID, rule_id: str, data: OverrideRequest
) -> OverrideResult:
    operation = OVERRIDE_RULES.get(rule_id)
    if operation is None:
        raise UnknownOverrideRuleError
    justification = (data.justification or "").strip()
    if not justification:
        raise OverrideJustificationRequiredError
    await auth_client.require_superadmin_actor(db, actor_id)
    prior, new = await operation(db, actor_id=actor_id, user_id=data.target_id)
    await _audit_and_commit(
        db,
        action="superadmin.override",
        actor_id=actor_id,
        target_type="user",
        target_id=str(data.target_id),
        prior_state=prior,
        new_state=new,
        payload={
            "rule_id": rule_id,
            "justification": justification,
            "outcome": "success",
        },
    )
    return OverrideResult(rule_id=rule_id, target_id=data.target_id, result="applied")


def _snapshot(backup: SystemBackup) -> dict[str, object]:
    return {
        "restore_status": backup.restore_status,
        "requested_restore_by": str(backup.requested_restore_by)
        if backup.requested_restore_by
        else None,
        "approved_restore_by": str(backup.approved_restore_by)
        if backup.approved_restore_by
        else None,
    }


def _read(backup: SystemBackup) -> RestoreRequestRead:
    return RestoreRequestRead(
        backup_id=backup.id,
        status=backup.restore_status,
        requested_by=backup.requested_restore_by,
        approved_by=backup.approved_restore_by,
        requested_at=backup.restore_requested_at,
    )


async def request_restore(
    db: AsyncSession, *, actor_id: uuid.UUID, backup_id: uuid.UUID
) -> RestoreRequestRead:
    await auth_client.require_superadmin_actor(db, actor_id)
    backup = await repository.lock_backup(db, backup_id)
    if backup is None:
        raise BackupNotFoundError
    if backup.restore_status is not None:
        raise RestoreAlreadyRequestedError
    prior = _snapshot(backup)
    repository.update_backup(
        backup,
        requested_restore_by=actor_id,
        approved_restore_by=None,
        restore_status="pending",
        restore_requested_at=datetime.now(UTC),
    )
    result = _read(backup)
    await _audit_and_commit(
        db,
        action="superadmin.backup_restore_requested",
        actor_id=actor_id,
        target_type="backup",
        target_id=str(backup_id),
        prior_state=prior,
        new_state=_snapshot(backup),
        payload={"outcome": "success"},
    )
    return result


async def approve_restore(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID,
    backup_id: uuid.UUID,
    storage: BackupStorage | None = None,
) -> RestoreRequestRead:
    await auth_client.require_superadmin_actor(db, actor_id)
    backup = await repository.lock_backup(db, backup_id)
    if backup is None:
        raise BackupNotFoundError
    if backup.restore_status != "pending" or backup.requested_restore_by is None:
        raise RestoreNotPendingError
    if backup.requested_restore_by == actor_id:
        raise DualAuthSameActorError
    await auth_client.require_superadmin_actor(db, backup.requested_restore_by)
    # The target is checked first: a forbidden one refuses with nothing changed,
    # and the request stays pending for when the setting is fixed.
    target_url = restore_target_url()
    store = require_storage(storage)
    prior = _snapshot(backup)
    # The SHA-256 gate runs before anything is written (AC-ADM-001.4).
    actual = await store.checksum(backup.storage_location)
    if not backup.checksum_sha256 or actual != backup.checksum_sha256:
        now = datetime.now(UTC)
        repository.update_backup(
            backup,
            approved_restore_by=actor_id,
            restore_status=RESTORE_FAILED,
            integrity_status=INTEGRITY_MISMATCH,
            restore_error=BackupChecksumMismatchError.code,
            restore_target=describe_target(target_url),
            restore_started_at=now,
            restore_completed_at=now,
        )
        await _audit_and_commit(
            db, **_finished_entry(backup, prior=prior, checksum_result="mismatch")
        )
        raise BackupChecksumMismatchError
    # Approval is authorization, never a claim that a restore has executed.
    repository.update_backup(
        backup,
        approved_restore_by=actor_id,
        restore_status=RESTORE_APPROVED,
        integrity_status=INTEGRITY_VERIFIED,
        restore_progress=0,
        restore_target=describe_target(target_url),
    )
    result = _read(backup)
    await _audit_and_commit(
        db,
        action="superadmin.backup_restore_approved",
        actor_id=actor_id,
        target_type="backup",
        target_id=str(backup_id),
        prior_state=prior,
        new_state=_snapshot(backup),
        payload={"outcome": "success"},
    )
    await trigger.start_restore(backup_id)
    return result


# ---------- restore target ----------


def _database_identity(url: str) -> tuple[str, int, str]:
    """Return ``(host, port, database)`` naming the database ``url`` reaches.

    Neon's pooled host is the direct host plus ``-pooler``; both reach the same
    database, so the suffix is dropped before comparing.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    label, dot, rest = host.partition(".")
    host = label.removesuffix("-pooler") + dot + rest
    database = unquote(parts.path.lstrip("/")) or unquote(parts.username or "")
    return host, parts.port or 5432, database


def describe_target(url: str) -> str:
    """``host/database`` for status and audit: never credentials."""
    host, port, database = _database_identity(url)
    suffix = "" if port == 5432 else f":{port}"
    return f"{host}{suffix}/{database}"


def restore_target_url() -> str:
    """Return RESTORE_DATABASE_URL, the only place a restore target comes from.

    Raises RestoreTargetForbiddenError (422) when it is unset or names the
    production database (``database_url`` or ``direct_database_url``).
    """
    configured = settings.restore_database_url
    target = configured.get_secret_value().strip() if configured else ""
    if not target:
        raise RestoreTargetForbiddenError
    production = {
        _database_identity(url)
        for url in (settings.database_url, settings.direct_database_url)
        if url
    }
    if _database_identity(target) in production:
        raise RestoreTargetForbiddenError
    return target


def backup_source_url() -> str:
    """The database the daily backup dumps: BACKUP_DATABASE_URL or DATABASE_URL."""
    configured = settings.backup_database_url
    return configured.get_secret_value() if configured else settings.database_url


# ---------- reads ----------


def _backup_read(backup: SystemBackup) -> BackupRead:
    return BackupRead(
        id=backup.id,
        created_at=backup.created_at,
        size_bytes=backup.byte_size,
        type=backup.backup_type,
        checksum_verified=backup.integrity_status == INTEGRITY_VERIFIED,
        status=backup.status,
        restore_status=backup.restore_status,
    )


async def list_backups(db: AsyncSession, *, actor_id: uuid.UUID) -> BackupList:
    """Every kept backup, newest first (AC-ADM-001.1)."""
    await auth_client.require_superadmin_actor(db, actor_id)
    rows = await repository.list_backups(db)
    return BackupList(
        items=[_backup_read(row) for row in rows],
        total=len(rows),
        retention_days=settings.backup_retention_days,
    )


def _status_read(backup: SystemBackup) -> RestoreStatusRead:
    return RestoreStatusRead(
        backup_id=backup.id,
        status=backup.restore_status,
        requested_by=backup.requested_restore_by,
        approved_by=backup.approved_restore_by,
        requested_at=backup.restore_requested_at,
        progress=RestoreProgress(
            percent=backup.restore_progress or 0,
            started_at=backup.restore_started_at,
            completed_at=backup.restore_completed_at,
        ),
        checksum_verified=backup.integrity_status == INTEGRITY_VERIFIED,
        error_code=backup.restore_error,
        target=backup.restore_target,
    )


async def get_restore_status(
    db: AsyncSession, *, actor_id: uuid.UUID, backup_id: uuid.UUID
) -> RestoreStatusRead:
    """A backup's restore request, its state, and its progress (AC-ADM-001.6)."""
    await auth_client.require_superadmin_actor(db, actor_id)
    backup = await repository.get_backup(db, backup_id)
    if backup is None:
        raise BackupNotFoundError
    if backup.restore_status is None or backup.requested_restore_by is None:
        raise RestoreNotRequestedError
    return _status_read(backup)


# ---------- restore job ----------


def _finished_entry(
    backup: SystemBackup, *, prior: dict[str, object], checksum_result: str
) -> dict[str, Any]:
    """The one audit row a finished restore writes (AC-ADM-001.8)."""

    def iso(value: datetime | None) -> str | None:
        return value.isoformat() if value is not None else None

    return {
        "action": RESTORE_FINISHED_ACTION,
        "actor_id": backup.approved_restore_by,
        "target_type": "backup",
        "target_id": str(backup.id),
        "prior_state": prior,
        "new_state": _snapshot(backup),
        "payload": {
            "outcome": "success"
            if backup.restore_status == RESTORE_SUCCEEDED
            else "failure",
            "backup_id": str(backup.id),
            "requested_by": str(backup.requested_restore_by)
            if backup.requested_restore_by
            else None,
            "approved_by": str(backup.approved_restore_by)
            if backup.approved_restore_by
            else None,
            "checksum_result": checksum_result,
            "target": backup.restore_target,
            "started_at": iso(backup.restore_started_at),
            "ended_at": iso(backup.restore_completed_at),
            "restore_status": backup.restore_status,
            "error_code": backup.restore_error,
        },
    }


def _error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    return str(code or type(exc).__name__)[:64]


async def run_restore(
    db: AsyncSession,
    storage: BackupStorage | None,
    *,
    backup_id: uuid.UUID,
    now: datetime | None = None,
) -> RestoreJobResult:
    """Run one approved restore into RESTORE_DATABASE_URL, once per run key.

    The run key is ``restore-<backup id>``: a retried invocation (Lambda, the
    daily sweep, or an operator) finds the marker and does nothing.
    """
    run_key = f"restore-{backup_id}"
    if await repository.get_job_run(db, run_key) is not None:
        backup = await repository.get_backup(db, backup_id)
        return RestoreJobResult(
            run_key=run_key,
            backup_id=backup_id,
            status=backup.restore_status if backup else None,
            skipped_duplicate_run=True,
        )
    backup = await repository.lock_backup(db, backup_id)
    if backup is None or backup.restore_status != RESTORE_APPROVED:
        await db.rollback()
        return RestoreJobResult(
            run_key=run_key,
            backup_id=backup_id,
            status=backup.restore_status if backup else None,
            skipped_duplicate_run=True,
        )
    started = now or datetime.now(UTC)
    prior = _snapshot(backup)
    repository.stage_job_run(
        db, run_key=run_key, kind=JOB_RESTORE, started_at=started, backup_id=backup_id
    )
    repository.update_backup(
        backup,
        restore_status=RESTORE_RUNNING,
        restore_started_at=started,
        restore_progress=5,
        restore_error=None,
    )
    location = backup.storage_location
    expected = backup.checksum_sha256 or ""
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return RestoreJobResult(
            run_key=run_key,
            backup_id=backup_id,
            status=RESTORE_RUNNING,
            skipped_duplicate_run=True,
        )

    reached = 5

    async def on_progress(percent: int) -> None:
        nonlocal reached
        reached = max(reached, min(int(percent), 99))
        row = await repository.lock_backup(db, backup_id)
        if row is not None:
            repository.update_backup(row, restore_progress=reached)
        await db.commit()

    failure: BaseException | None = None
    try:
        target_url = restore_target_url()
        store = require_storage(storage)
        await store.restore(
            location,
            target_url=target_url,
            expected_sha256=expected,
            on_progress=on_progress,
        )
    except Exception as exc:  # recorded, audited, and reported below
        failure = exc
        logger.warning(
            "superadmin_ops.restore_failed",
            extra={"backup_id": str(backup_id), "error": _error_code(exc)},
        )

    if isinstance(failure, BackupChecksumMismatchError):
        checksum_result = "mismatch"
    elif reached >= CHECKSUM_VERIFIED_PROGRESS:
        checksum_result = "verified"
    else:
        checksum_result = "not_checked"

    ended = datetime.now(UTC)
    backup = await repository.lock_backup(db, backup_id)
    run = await repository.get_job_run(db, run_key)
    if backup is None or run is None:  # pragma: no cover - deleted mid-run
        await db.rollback()
        return RestoreJobResult(run_key=run_key, backup_id=backup_id, status=None)
    fields: dict[str, object] = {"restore_completed_at": ended}
    if failure is None:
        fields |= {"restore_status": RESTORE_SUCCEEDED, "restore_progress": 100}
    else:
        fields |= {
            "restore_status": RESTORE_FAILED,
            "restore_error": _error_code(failure),
        }
        if checksum_result == "mismatch":
            fields["integrity_status"] = INTEGRITY_MISMATCH
    repository.update_backup(backup, **fields)
    repository.update_job_run(
        run,
        status=JOB_SUCCEEDED if failure is None else JOB_FAILED,
        error=None if failure is None else _error_code(failure),
        completed_at=ended,
    )
    await _audit_and_commit(
        db, **_finished_entry(backup, prior=prior, checksum_result=checksum_result)
    )
    return RestoreJobResult(
        run_key=run_key, backup_id=backup_id, status=backup.restore_status
    )


async def run_approved_restores(
    db: AsyncSession, storage: BackupStorage | None
) -> list[RestoreJobResult]:
    """Run every approved restore not yet started: the fallback for a lost
    invocation from the approve endpoint."""
    results = []
    for backup_id in await repository.list_backup_ids_with_restore_status(
        db, RESTORE_APPROVED
    ):
        results.append(await run_restore(db, storage, backup_id=backup_id))
    return results


# ---------- daily backup job ----------


def default_backup_run_key(at: datetime) -> str:
    """``backup-YYYY-MM-DD``, by the Manila calendar date."""
    return f"backup-{at.astimezone(MANILA).date().isoformat()}"


def _failure_reason(exc: BaseException) -> str:
    """A reason safe to store and email: no connection strings."""
    if isinstance(exc, BackupToolError):
        reason = str(exc)
    elif isinstance(exc, BackupChecksumMismatchError):
        reason = "the stored file's SHA-256 did not match the dump"
    elif getattr(exc, "code", None):
        reason = f"{exc.code}: {getattr(exc, 'detail', '')}".rstrip(": ")
    else:
        reason = type(exc).__name__
    return reason[:255]


def _stage_failure_alerts(
    db: AsyncSession,
    superadmin_ids: list[uuid.UUID],
    *,
    run_key: str,
    reason: str,
    failed_at: datetime,
) -> None:
    """One email per Superadmin, through the outbox (AC-ADM-001.9)."""
    for user_id in superadmin_ids:
        publish_transactional(
            db,
            Event(
                name=BACKUP_FAILED_EVENT,
                payload={
                    "user_id": str(user_id),
                    "run_key": run_key,
                    "reason": reason,
                    "failed_at": failed_at.isoformat(),
                },
            ),
        )


async def run_scheduled_backup(
    db: AsyncSession,
    storage: BackupStorage | None,
    *,
    now: datetime | None = None,
    run_key: str | None = None,
) -> BackupJobResult:
    """Take today's backup once, alert on failure, then apply retention.

    The run key (``backup-YYYY-MM-DD``) makes a retry after success a no-op. A
    retry after a failure runs again, but the failure alert goes out once per
    run key.
    """
    started = now or datetime.now(UTC)
    key = run_key or default_backup_run_key(started)

    run = await repository.get_job_run(db, key)
    if run is not None and (
        run.status == JOB_SUCCEEDED
        or (
            run.status == JOB_RUNNING
            and run.started_at is not None
            and _aware(run.started_at) > started - STALE_BACKUP_RUN
        )
    ):
        return BackupJobResult(
            run_key=key, status=run.status, skipped_duplicate_run=True
        )
    if run is None:
        repository.stage_job_run(db, run_key=key, kind=JOB_BACKUP, started_at=started)
    else:
        repository.update_job_run(
            run, status=JOB_RUNNING, started_at=started, error=None, completed_at=None
        )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return BackupJobResult(
            run_key=key, status=JOB_RUNNING, skipped_duplicate_run=True
        )

    try:
        store = require_storage(storage)
        stored = await store.create_backup(
            source_url=backup_source_url(), name=f"{settings.environment}/{key}"
        )
        # Read back what was written: a backup is only listed as verified
        # when the stored copy hashes to what was dumped.
        if await store.checksum(stored.location) != stored.sha256:
            raise BackupChecksumMismatchError
    except Exception as exc:  # recorded and alerted below
        failed_at = datetime.now(UTC)
        reason = _failure_reason(exc)
        logger.warning(
            "superadmin_ops.backup_failed",
            extra={"run_key": key, "reason": reason},
        )
        run = await repository.get_job_run(db, key)
        alerted = False
        if run is not None:
            if run.alerted_at is None:
                superadmins = await iam_service.list_group_member_ids(
                    db, SUPERADMIN_GROUP
                )
                _stage_failure_alerts(
                    db, superadmins, run_key=key, reason=reason, failed_at=failed_at
                )
                alerted = True
            repository.update_job_run(
                run,
                status=JOB_FAILED,
                error=reason,
                completed_at=failed_at,
                alerted_at=run.alerted_at or failed_at,
            )
        await db.commit()
        return BackupJobResult(
            run_key=key, status=JOB_FAILED, error=reason, alerted=alerted
        )

    finished = datetime.now(UTC)
    backup = repository.add_backup(
        db,
        backup_type=BACKUP_TYPE_SCHEDULED,
        byte_size=stored.size_bytes,
        checksum_sha256=stored.sha256,
        status=BACKUP_COMPLETED,
        integrity_status=INTEGRITY_VERIFIED,
        storage_location=stored.location,
        created_at=started,
        completed_at=finished,
    )
    await db.flush()
    run = await repository.get_job_run(db, key)
    if run is not None:
        repository.update_job_run(
            run, status=JOB_SUCCEEDED, backup_id=backup.id, completed_at=finished
        )
    await db.commit()
    # Retention runs only after a good backup, so a run of failures can never
    # leave the system with nothing to restore.
    pruned = await prune_expired_backups(db, store, now=started)
    return BackupJobResult(
        run_key=key, status=JOB_SUCCEEDED, backup_id=backup.id, pruned=pruned
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def prune_expired_backups(
    db: AsyncSession, storage: BackupStorage, *, now: datetime | None = None
) -> int:
    """Delete backups older than BACKUP_RETENTION_DAYS (AC-ADM-001.10).

    The stored file goes first, then the row, so a failure never leaves a row
    pointing at nothing. A backup whose restore is approved or running is kept
    until it finishes.
    """
    at = now or datetime.now(UTC)
    cutoff = at - timedelta(days=settings.backup_retention_days)
    expired = await repository.list_expired_backups(
        db, created_before=cutoff, keep_statuses=(RESTORE_APPROVED, RESTORE_RUNNING)
    )
    for backup in expired:
        await storage.delete(backup.storage_location)
        await repository.delete_backup(db, backup)
    await db.commit()
    if expired:
        logger.info("superadmin_ops.backups_pruned", extra={"deleted": len(expired)})
    return len(expired)
