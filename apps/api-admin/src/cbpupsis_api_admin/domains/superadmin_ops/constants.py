"""Fixed values for the Superadmin operations domain.

The permission names are also declared, independently, in
``scripts/seed_iam.py``; ``tests/domains/iam/test_permission_constants.py``
compares the two copies.
"""

from __future__ import annotations

MANAGE_OVERRIDE = "ManageOverride"
REQUEST_BACKUP_RESTORE = "RequestBackupRestore"
APPROVE_BACKUP_RESTORE = "ApproveBackupRestore"

#: Restore states, in order. ``failed`` can follow any of the others.
RESTORE_PENDING = "pending"
RESTORE_APPROVED = "approved"
RESTORE_RUNNING = "running"
RESTORE_SUCCEEDED = "succeeded"
RESTORE_FAILED = "failed"

#: ``system_backups.integrity_status`` values.
INTEGRITY_UNVERIFIED = "unverified"
INTEGRITY_VERIFIED = "verified"
INTEGRITY_MISMATCH = "mismatch"

#: ``system_backups.backup_type`` of the daily job.
BACKUP_TYPE_SCHEDULED = "scheduled"
BACKUP_COMPLETED = "completed"

#: ``backup_job_runs`` kinds and states.
JOB_BACKUP = "backup"
JOB_RESTORE = "restore"
JOB_RUNNING = "running"
JOB_SUCCEEDED = "succeeded"
JOB_FAILED = "failed"

#: Audit action written once per finished restore (AC-ADM-001.8).
RESTORE_FINISHED_ACTION = "superadmin.backup_restore_finished"

#: Outbox event emailed to every Superadmin when a scheduled backup fails
#: (AC-ADM-001.9). Declared in the notifications domain's NOTIFICATION_TYPES.
BACKUP_FAILED_EVENT = "superadmin.backup_failed"
