"""Errors the Superadmin operations domain raises."""

from __future__ import annotations

from cbpupsis_core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)


class SuperadminOpsError(AppError):
    """Base for every error raised by Superadmin operations."""


class UnknownOverrideRuleError(SuperadminOpsError, NotFoundError):
    def __init__(self) -> None:
        super().__init__("Unknown override rule")


class OverrideJustificationRequiredError(SuperadminOpsError, ValidationError):
    code = "OVERRIDE_JUSTIFICATION_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Override justification is required")


class BackupNotFoundError(SuperadminOpsError, NotFoundError):
    def __init__(self) -> None:
        super().__init__("Backup not found")


class RestoreNotRequestedError(SuperadminOpsError, NotFoundError):
    def __init__(self) -> None:
        super().__init__("No restore was requested for this backup")


class RestoreAlreadyRequestedError(SuperadminOpsError, ConflictError):
    def __init__(self) -> None:
        super().__init__("A restore request already exists")


class RestoreNotPendingError(SuperadminOpsError, ConflictError):
    def __init__(self) -> None:
        super().__init__("Restore request is not pending")


class DualAuthSameActorError(SuperadminOpsError, ForbiddenError):
    code = "DUAL_AUTH_SAME_ACTOR"

    def __init__(self) -> None:
        super().__init__("A different Superadmin must approve the restore")


class BackupChecksumMismatchError(SuperadminOpsError, ConflictError):
    code = "BACKUP_CHECKSUM_MISMATCH"

    def __init__(self) -> None:
        super().__init__(
            "The backup's SHA-256 does not match; the restore was stopped "
            "before anything was written"
        )


class RestoreTargetForbiddenError(SuperadminOpsError, ValidationError):
    code = "RESTORE_TARGET_FORBIDDEN"

    def __init__(self) -> None:
        super().__init__(
            "RESTORE_DATABASE_URL must name an isolated database, never production"
        )


class BackupStorageNotConfiguredError(SuperadminOpsError):
    """BACKUP_BUCKET is unset, so no backup can be read or written."""

    status_code = 503
    code = "BACKUP_STORAGE_NOT_CONFIGURED"

    def __init__(self) -> None:
        super().__init__("BACKUP_BUCKET is not set; there is no backup storage")


class BackupToolError(RuntimeError):
    """``pg_dump`` or ``pg_restore`` failed. Raised inside jobs, never answered.

    The message names the tool and its exit status only: their output can carry
    a host name, and is logged separately rather than stored or emailed.
    """
