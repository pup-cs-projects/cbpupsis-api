"""Superadmin operation request and response contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class OverrideRequest(BaseModel):
    target_id: uuid.UUID
    justification: str | None = Field(default=None, max_length=2000)


class OverrideResult(BaseModel):
    rule_id: str
    target_id: uuid.UUID
    result: str


class RestoreRequestRead(BaseModel):
    backup_id: uuid.UUID
    status: str
    requested_by: uuid.UUID
    approved_by: uuid.UUID | None
    requested_at: datetime


RestoreStatus = Literal["pending", "approved", "running", "succeeded", "failed"]


class BackupRead(BaseModel):
    """One backup in the Superadmin's list (AC-ADM-001.1)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: uuid.UUID
    created_at: datetime
    size_bytes: int
    type: str
    checksum_verified: bool
    status: str
    #: The backup's restore state, or ``None`` when no restore was requested.
    restore_status: RestoreStatus | None = None


class BackupList(BaseModel):
    """Every backup still kept, newest first."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    items: list[BackupRead]
    total: int
    retention_days: int


class RestoreProgress(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    #: 0 to 100.
    percent: int = Field(ge=0, le=100)
    started_at: datetime | None = None
    completed_at: datetime | None = None


class RestoreStatusRead(BaseModel):
    """A backup's restore request and its progress (AC-ADM-001.6)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    backup_id: uuid.UUID
    status: RestoreStatus
    #: Lets the client hide Approve from the requester: the API refuses that
    #: approval anyway (403 DUAL_AUTH_SAME_ACTOR).
    requested_by: uuid.UUID
    approved_by: uuid.UUID | None
    requested_at: datetime
    progress: RestoreProgress
    checksum_verified: bool
    #: An error code when ``status`` is ``failed``, otherwise ``None``.
    error_code: str | None = None
    #: ``host/database`` the restore writes into, never credentials.
    target: str | None = None


class BackupJobResult(BaseModel):
    """What one run of the daily backup job did."""

    run_key: str
    status: str
    skipped_duplicate_run: bool = False
    backup_id: uuid.UUID | None = None
    error: str | None = None
    alerted: bool = False
    pruned: int = 0


class RestoreJobResult(BaseModel):
    """What one run of the restore job did."""

    run_key: str
    backup_id: uuid.UUID
    status: str | None
    skipped_duplicate_run: bool = False
