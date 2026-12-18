"""US-ADM-001 acceptance checks: daily backups, 30 day retention, approved restores.

Storage is the in-memory :class:`FakeBackupStorage`: no pg_dump, pg_restore, or
S3 call runs here. The rules under test (run keys, the SHA-256 gate, the
restore target, the audit row, the failure alert, retention) all live in
``superadmin_ops/service.py`` and talk to storage only through its interface.

The infrastructure half of AC-ADM-001.10 (the schedule is daily and the bucket
keeps 30 days) is checked in cbpupsis-infra, which owns that configuration:
``scripts/check_backup_policy.py`` and ``modules/environment/tests``.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from cbpupsis_api_admin import backup_worker
from cbpupsis_api_admin.domains.superadmin_ops import service
from cbpupsis_api_admin.domains.superadmin_ops.constants import (
    APPROVE_BACKUP_RESTORE,
    REQUEST_BACKUP_RESTORE,
    RESTORE_FINISHED_ACTION,
)
from cbpupsis_api_admin.domains.superadmin_ops.exceptions import (
    BackupChecksumMismatchError,
    BackupToolError,
)
from cbpupsis_api_admin.domains.superadmin_ops.storage import (
    StoredBackup,
    get_backup_storage,
    libpq_connection,
)
from cbpupsis_core.config import settings
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.superadmin_ops import BackupJobRun, SystemBackup
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    CHAIR_GROUP,
    DEAN_GROUP,
    FINANCE_GROUP,
    REGISTRAR_GROUP,
    SUPERADMIN_GROUP,
)
from cbpupsis_shared.domains.users import service as users_service
from main import app

BACKUPS = "/api/v1/superadmin/backups"
RESTORE_URL = "postgresql://restore_owner:pw@restore-db.example.org/restore"
RESTORE_TARGET = "restore-db.example.org/restore"
NOW = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeBackupStorage:
    """In-memory :class:`BackupStorage`; records what each job asked of it."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.dumps = 0
        self.checksums = 0
        self.restored: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.fail_dump: Exception | None = None
        self.during_restore: Callable[[], Awaitable[None]] | None = None

    def put(self, name: str, data: bytes) -> str:
        location = f"memory://{name}.dump"
        self.files[location] = data
        return location

    async def create_backup(self, *, source_url: str, name: str) -> StoredBackup:
        self.dumps += 1
        if self.fail_dump is not None:
            raise self.fail_dump
        data = f"pg_dump of {name}".encode()
        location = self.put(name, data)
        return StoredBackup(
            location=location, size_bytes=len(data), sha256=sha256(data)
        )

    async def checksum(self, location: str) -> str:
        self.checksums += 1
        return sha256(self.files[location])

    async def restore(self, location, *, target_url, expected_sha256, on_progress):
        if sha256(self.files[location]) != expected_sha256:
            raise BackupChecksumMismatchError
        await on_progress(service.CHECKSUM_VERIFIED_PROGRESS)
        if self.during_restore is not None:
            await self.during_restore()
        self.restored.append((location, target_url))
        await on_progress(95)

    async def delete(self, location: str) -> None:
        self.deleted.append(location)
        self.files.pop(location, None)


@pytest.fixture
async def ops_grants(db, superadmin_headers):
    """Attach the Superadmin operation permissions the seed gives the group."""
    actions = [REQUEST_BACKUP_RESTORE, APPROVE_BACKUP_RESTORE]
    for action in actions:
        await iam_service.create_permission(db, action=action)
    policy = await iam_service.create_policy(
        db, name="BackupOpsTest", permission_actions=actions
    )
    group = await db.scalar(select(Group).where(Group.name == SUPERADMIN_GROUP))
    await iam_service.attach_policy_to_group(db, group.id, policy.id)
    return superadmin_headers


@pytest.fixture
def storage(client) -> FakeBackupStorage:
    """The fake behind the approve endpoint; the client fixture clears it."""
    fake = FakeBackupStorage()
    app.dependency_overrides[get_backup_storage] = lambda: fake
    return fake


@pytest.fixture
def restore_target(monkeypatch) -> str:
    monkeypatch.setattr(settings, "restore_database_url", SecretStr(RESTORE_URL))
    return RESTORE_URL


@pytest.fixture
async def second_superadmin(db, make_user, ops_grants):
    """Another live Superadmin with an MFA session, to approve."""
    user = await make_user("second-superadmin@example.com")
    await users_service.mark_email_verified(db, user.id)
    group = await db.scalar(select(Group).where(Group.name == SUPERADMIN_GROUP))
    await iam_service.add_user_to_group(db, user.id, group.id)
    pair = await auth_service.issue_role_session(
        db, user.id, role="superadmin", mfa=True, ip_address="127.0.0.1"
    )
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def _backup(
    db,
    storage: FakeBackupStorage,
    *,
    data: bytes = b"a good dump",
    recorded: bytes | None = None,
    created_at: datetime | None = None,
) -> SystemBackup:
    """A stored backup whose recorded SHA-256 is that of ``recorded``."""
    name = f"test/{uuid.uuid4()}"
    backup = SystemBackup(
        backup_type="scheduled",
        byte_size=len(data),
        checksum_sha256=sha256(recorded if recorded is not None else data),
        status="completed",
        integrity_status="verified",
        storage_location=storage.put(name, data),
    )
    if created_at is not None:
        backup.created_at = created_at
    db.add(backup)
    await db.commit()
    return backup


async def _restore_rows(db, backup_id) -> list[AuditEntry]:
    return list(
        await db.scalars(
            select(AuditEntry).where(
                AuditEntry.action == RESTORE_FINISHED_ACTION,
                AuditEntry.target_id == str(backup_id),
            )
        )
    )


# ---------- AC-ADM-001.1 ----------


async def test_ac_adm_001_1_list_returns_date_size_type_and_checksum(
    client, db, ops_grants, storage
):
    good = await _backup(db, storage)
    unverified = await _backup(db, storage, data=b"older")
    unverified.integrity_status = "unverified"
    await db.commit()

    response = await client.get(BACKUPS, headers=ops_grants)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2 and body["retentionDays"] == 30
    rows = {row["id"]: row for row in body["items"]}
    for row in rows.values():
        assert {"createdAt", "sizeBytes", "type", "checksumVerified"} <= set(row)
    assert rows[str(good.id)]["sizeBytes"] == len(b"a good dump")
    assert rows[str(good.id)]["type"] == "scheduled"
    assert rows[str(good.id)]["checksumVerified"] is True
    assert rows[str(unverified.id)]["checksumVerified"] is False


# ---------- AC-ADM-001.2 ----------


async def test_ac_adm_001_2_request_is_pending_and_a_second_is_409(
    client, db, ops_grants, storage
):
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"

    first = await client.post(path, headers=ops_grants)
    assert first.status_code == 202, first.text
    assert first.json()["status"] == "pending"

    second = await client.post(path, headers=ops_grants)
    assert second.status_code == 409
    await db.refresh(backup)
    assert backup.restore_status == "pending"


# ---------- AC-ADM-001.3 ----------


async def test_ac_adm_001_3_requester_cannot_approve_own_request(
    client, db, ops_grants, storage, restore_target
):
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202

    response = await client.post(path + "/approve", headers=ops_grants)

    assert response.status_code == 403
    assert response.json()["code"] == "DUAL_AUTH_SAME_ACTOR"
    await db.refresh(backup)
    assert backup.restore_status == "pending"
    assert storage.checksums == 0 and storage.restored == []


# ---------- AC-ADM-001.4 ----------


async def test_ac_adm_001_4_corrupted_file_is_409_failed_and_nothing_written(
    client, db, ops_grants, storage, restore_target, second_superadmin
):
    _, approver = second_superadmin
    backup = await _backup(db, storage, data=b"corrupted bytes", recorded=b"original")
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202

    response = await client.post(path + "/approve", headers=approver)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "BACKUP_CHECKSUM_MISMATCH"
    await db.refresh(backup)
    assert backup.restore_status == "failed"
    assert backup.integrity_status == "mismatch"
    assert storage.restored == []
    assert await db.scalar(select(func.count()).select_from(BackupJobRun)) == 0
    [row] = await _restore_rows(db, backup.id)
    assert row.payload["checksum_result"] == "mismatch"

    status = (await client.get(path, headers=ops_grants)).json()
    assert status["status"] == "failed"
    assert status["errorCode"] == "BACKUP_CHECKSUM_MISMATCH"
    assert status["checksumVerified"] is False


async def test_ac_adm_001_4_file_changed_after_approval_is_never_restored(
    client, db, ops_grants, storage, restore_target, second_superadmin
):
    _, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200
    storage.files[backup.storage_location] = b"tampered after approval"

    result = await service.run_restore(db, storage, backup_id=backup.id)

    assert result.status == "failed"
    assert storage.restored == []
    await db.refresh(backup)
    assert backup.restore_error == "BACKUP_CHECKSUM_MISMATCH"
    [row] = await _restore_rows(db, backup.id)
    assert row.payload["checksum_result"] == "mismatch"


# ---------- AC-ADM-001.5 ----------


@pytest.mark.parametrize(
    ("database_url", "restore_url"),
    [
        # The same URL as production.
        (
            "postgresql://app:pw@ep-cool-1.ap-southeast-1.aws.neon.tech/app",
            "postgresql://app:pw@ep-cool-1.ap-southeast-1.aws.neon.tech/app",
        ),
        # Another role and driver on the same database still is production.
        (
            "postgresql+asyncpg://app:pw@ep-cool-1.ap-southeast-1.aws.neon.tech/app",
            "postgresql://owner:other@EP-COOL-1.ap-southeast-1.aws.neon.tech:5432/app",
        ),
        # Neon's pooled host reaches the same database as its direct host.
        (
            "postgresql://app:pw@ep-cool-1-pooler.ap-southeast-1.aws.neon.tech/app",
            "postgresql://owner:pw@ep-cool-1.ap-southeast-1.aws.neon.tech/app",
        ),
        # Unset: there is no isolated target, so nothing may run.
        ("postgresql://app:pw@ep-cool-1.ap-southeast-1.aws.neon.tech/app", None),
    ],
)
async def test_ac_adm_001_5_production_target_is_422_and_nothing_runs(
    client,
    db,
    ops_grants,
    storage,
    second_superadmin,
    monkeypatch,
    database_url,
    restore_url,
):
    _, approver = second_superadmin
    monkeypatch.setattr(settings, "database_url", database_url)
    monkeypatch.setattr(
        settings,
        "restore_database_url",
        SecretStr(restore_url) if restore_url else None,
    )
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202

    response = await client.post(path + "/approve", headers=approver)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "RESTORE_TARGET_FORBIDDEN"
    await db.refresh(backup)
    assert backup.restore_status == "pending"
    assert backup.approved_restore_by is None
    assert storage.checksums == 0 and storage.restored == []
    assert await db.scalar(select(func.count()).select_from(BackupJobRun)) == 0
    assert await _restore_rows(db, backup.id) == []


async def test_ac_adm_001_5_target_turned_production_before_the_job_runs(
    client, db, ops_grants, storage, restore_target, second_superadmin, monkeypatch
):
    _, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200
    monkeypatch.setattr(
        settings, "restore_database_url", SecretStr(settings.database_url)
    )

    result = await service.run_restore(db, storage, backup_id=backup.id)

    assert result.status == "failed"
    assert storage.restored == []
    await db.refresh(backup)
    assert backup.restore_error == "RESTORE_TARGET_FORBIDDEN"


def test_ac_adm_001_5_restore_target_comes_only_from_the_setting(restore_target):
    assert service.restore_target_url() == RESTORE_URL
    assert service.describe_target(RESTORE_URL) == RESTORE_TARGET
    url, env = libpq_connection(
        "postgresql+asyncpg://owner:s3cret@host.example/db?ssl=require"
    )
    assert url == "postgresql://owner@host.example/db?sslmode=require"
    assert env == {"PGPASSWORD": "s3cret"}


# ---------- AC-ADM-001.6 ----------


async def test_ac_adm_001_6_status_reports_each_state_and_progress(
    client, db, ops_grants, registered_user, storage, restore_target, second_superadmin
):
    approver_user, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.get(path, headers=ops_grants)).status_code == 404
    assert (await client.post(path, headers=ops_grants)).status_code == 202

    pending = (await client.get(path, headers=ops_grants)).json()
    assert pending["status"] == "pending"
    # Who asked: the client hides Approve from this user.
    assert pending["requestedBy"] == registered_user["id"]
    assert pending["approvedBy"] is None
    assert pending["progress"] == {"percent": 0, "startedAt": None, "completedAt": None}

    assert (await client.post(path + "/approve", headers=approver)).status_code == 200
    approved = (await client.get(path, headers=ops_grants)).json()
    assert approved["status"] == "approved"
    assert approved["approvedBy"] == str(approver_user.id)
    assert approved["checksumVerified"] is True
    assert approved["target"] == RESTORE_TARGET

    seen: list[dict] = []

    async def read_while_running() -> None:
        seen.append((await client.get(path, headers=ops_grants)).json())

    storage.during_restore = read_while_running
    await service.run_restore(db, storage, backup_id=backup.id)

    [running] = seen
    assert running["status"] == "running"
    assert running["progress"]["percent"] == service.CHECKSUM_VERIFIED_PROGRESS
    assert running["progress"]["startedAt"] is not None
    assert running["progress"]["completedAt"] is None

    done = (await client.get(path, headers=ops_grants)).json()
    assert done["status"] == "succeeded"
    assert done["progress"]["percent"] == 100
    assert done["progress"]["completedAt"] is not None
    assert done["errorCode"] is None


async def test_ac_adm_001_6_status_of_a_failed_restore(
    client, db, ops_grants, storage, restore_target, second_superadmin
):
    _, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200

    async def explode() -> None:
        raise BackupToolError("pg_restore exited with status 1")

    storage.during_restore = explode
    await service.run_restore(db, storage, backup_id=backup.id)

    failed = (await client.get(path, headers=ops_grants)).json()
    assert failed["status"] == "failed"
    assert failed["errorCode"] == "BackupToolError"
    assert failed["progress"]["completedAt"] is not None


# ---------- AC-ADM-001.7 ----------


ROLE_GROUPS = {
    "chair": CHAIR_GROUP,
    "dean": DEAN_GROUP,
    "registrar": REGISTRAR_GROUP,
    "finance": FINANCE_GROUP,
}


@pytest.mark.parametrize("role", list(ROLE_GROUPS))
@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", ""),
        ("POST", "/{id}/restore-requests"),
        ("POST", "/{id}/restore-requests/approve"),
        ("GET", "/{id}/restore-requests"),
    ],
)
async def test_ac_adm_001_7_admin_roles_get_superadmin_role_required(
    client, db, make_user, role_groups, ops_grants, storage, role, method, suffix
):
    backup = await _backup(db, storage)
    user = await make_user(f"{role}@example.com")
    await users_service.mark_email_verified(db, user.id)
    group = await db.scalar(select(Group).where(Group.name == ROLE_GROUPS[role]))
    await iam_service.add_user_to_group(db, user.id, group.id)
    # Even holding the permissions, an Admin session is not a Superadmin one.
    for action in (REQUEST_BACKUP_RESTORE, APPROVE_BACKUP_RESTORE):
        await iam_service.attach_policy_to_user(
            db,
            user.id,
            (
                await iam_service.create_policy(
                    db, name=f"{role}-{action}", permission_actions=[action]
                )
            ).id,
        )
    pair = await auth_service.issue_role_session(
        db, user.id, role="admin", mfa=True, ip_address="127.0.0.1"
    )
    headers = {"Authorization": f"Bearer {pair.access_token}"}

    response = await client.request(
        method, BACKUPS + suffix.format(id=backup.id), headers=headers
    )

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "SUPERADMIN_ROLE_REQUIRED"
    await db.refresh(backup)
    assert backup.restore_status is None


async def test_ac_adm_001_7_superadmin_gets_200_or_202_on_all_four(
    client, db, ops_grants, storage, restore_target, second_superadmin
):
    _, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"

    assert (await client.get(BACKUPS, headers=ops_grants)).status_code == 200
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.get(path, headers=ops_grants)).status_code == 200
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200


# ---------- AC-ADM-001.8 ----------


async def test_ac_adm_001_8_finished_restore_writes_one_audit_row(
    client, db, ops_grants, registered_user, storage, restore_target, second_superadmin
):
    approver_user, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200

    result = await service.run_restore(db, storage, backup_id=backup.id)

    assert result.status == "succeeded"
    assert storage.restored == [(backup.storage_location, RESTORE_URL)]
    [row] = await _restore_rows(db, backup.id)
    await db.refresh(backup)
    assert row.actor_id == approver_user.id
    assert row.payload["requested_by"] == registered_user["id"]
    assert row.payload["approved_by"] == str(approver_user.id)
    assert row.payload["requested_by"] != row.payload["approved_by"]
    assert row.payload["backup_id"] == str(backup.id)
    assert row.payload["checksum_result"] == "verified"
    assert row.payload["target"] == RESTORE_TARGET
    assert "pw" not in str(row.payload)
    assert row.payload["started_at"] and row.payload["ended_at"]
    assert row.payload["started_at"] <= row.payload["ended_at"]
    assert row.payload["restore_status"] == "succeeded"


async def test_ac_adm_001_8_retried_restore_job_does_not_run_twice(
    client, db, ops_grants, storage, restore_target, second_superadmin
):
    _, approver = second_superadmin
    backup = await _backup(db, storage)
    path = f"{BACKUPS}/{backup.id}/restore-requests"
    assert (await client.post(path, headers=ops_grants)).status_code == 202
    assert (await client.post(path + "/approve", headers=approver)).status_code == 200

    first = await service.run_restore(db, storage, backup_id=backup.id)
    retry = await service.run_restore(db, storage, backup_id=backup.id)
    swept = await service.run_approved_restores(db, storage)

    assert first.status == "succeeded" and not first.skipped_duplicate_run
    assert retry.skipped_duplicate_run and retry.status == "succeeded"
    assert swept == []
    assert len(storage.restored) == 1
    assert len(await _restore_rows(db, backup.id)) == 1


# ---------- AC-ADM-001.9 ----------


async def test_ac_adm_001_9_failed_backup_alerts_every_superadmin_once(
    db, ops_grants, second_superadmin, drain_outbox, sent_emails, registered_user
):
    approver_user, _ = second_superadmin
    storage = FakeBackupStorage()
    storage.fail_dump = BackupToolError("pg_dump exited with status 1")

    result = await service.run_scheduled_backup(db, storage, now=NOW)

    assert result.status == "failed" and result.alerted
    assert result.error == "pg_dump exited with status 1"
    assert await db.scalar(select(func.count()).select_from(SystemBackup)) == 0
    await drain_outbox()
    alerts = [
        m
        for m in sent_emails
        if m["subject"] == "[CBPUPSIS] Scheduled database backup failed"
    ]
    assert sorted(m["to"] for m in alerts) == sorted(
        [registered_user["email"], approver_user.email]
    )
    run = await db.scalar(select(BackupJobRun))
    assert run.status == "failed" and run.alerted_at is not None
    for message in alerts:
        assert "pg_dump exited with status 1" in message["body"]  # the reason
        assert "backup-2026-12-06" in message["body"]  # 02:00 Manila, 6 December
        assert run.completed_at.isoformat()[:16] in message["body"]  # the time

    # A retry of the same run fails again but does not alert again.
    retry = await service.run_scheduled_backup(db, storage, now=NOW)
    assert retry.status == "failed" and not retry.alerted
    await drain_outbox()
    assert len([m for m in sent_emails if m["subject"] == alerts[0]["subject"]]) == 2


async def test_ac_adm_001_9_missing_storage_is_a_failure_that_alerts(
    db, ops_grants, drain_outbox, sent_emails
):
    result = await service.run_scheduled_backup(db, None, now=NOW)

    assert result.status == "failed" and result.alerted
    assert "BACKUP_STORAGE_NOT_CONFIGURED" in (result.error or "")
    await drain_outbox()
    assert [m["subject"] for m in sent_emails if "backup" in m["subject"]] == [
        "[CBPUPSIS] Scheduled database backup failed"
    ]


# ---------- AC-ADM-001.10 ----------


async def test_ac_adm_001_10_retention_removes_31_day_old_keeps_29(db, storage):
    kept = await _backup(db, storage, created_at=NOW - timedelta(days=29))
    removed = await _backup(db, storage, created_at=NOW - timedelta(days=31))
    kept_location, removed_location = kept.storage_location, removed.storage_location
    kept_id, removed_id = kept.id, removed.id

    pruned = await service.prune_expired_backups(db, storage, now=NOW)

    assert pruned == 1
    remaining = set(await db.scalars(select(SystemBackup.id)))
    assert remaining == {kept_id}
    assert removed_id not in remaining
    assert storage.deleted == [removed_location]
    assert kept_location in storage.files


async def test_ac_adm_001_10_retention_keeps_a_backup_being_restored(db, storage):
    old = await _backup(db, storage, created_at=NOW - timedelta(days=31))
    old.restore_status = "running"
    await db.commit()

    assert await service.prune_expired_backups(db, storage, now=NOW) == 0
    assert storage.deleted == []


async def test_ac_adm_001_10_daily_backup_runs_once_and_applies_retention(
    client, db, ops_grants, storage
):
    expired = await _backup(db, storage, created_at=NOW - timedelta(days=31))
    expired_id = expired.id

    first = await service.run_scheduled_backup(db, storage, now=NOW)
    retry = await service.run_scheduled_backup(db, storage, now=NOW)

    assert first.status == "succeeded" and first.pruned == 1
    assert first.run_key == "backup-2026-12-06"
    assert retry.skipped_duplicate_run and retry.status == "succeeded"
    assert storage.dumps == 1
    backups = list(await db.scalars(select(SystemBackup)))
    assert [b.id for b in backups] == [first.backup_id]
    assert expired_id not in {b.id for b in backups}
    [backup] = backups
    assert backup.backup_type == "scheduled"
    assert backup.integrity_status == "verified"
    assert backup.checksum_sha256 == sha256(storage.files[backup.storage_location])

    listed = (await client.get(BACKUPS, headers=ops_grants)).json()["items"]
    assert [row["checksumVerified"] for row in listed] == [True]

    # The next day is a new run key, so it takes a new backup.
    next_day = await service.run_scheduled_backup(
        db, storage, now=NOW + timedelta(days=1)
    )
    assert next_day.status == "succeeded" and storage.dumps == 2


async def test_ac_adm_001_10_worker_check_job_touches_nothing():
    result = await backup_worker.run_job("check")

    assert result["job"] == "check"
    assert set(result) == {"job", "storageConfigured", "restoreTargetConfigured"}
