"""The daily database backup and approved restores (US-ADM-001).

Deployed, :func:`lambda_handler` is the backup worker Lambda in cbpupsis-infra
(``backup-worker-lambda-<env>``), on an image with the PostgreSQL client tools
(``docker/backup-worker``). It is invoked three ways:

- ``{"job": "backup"}`` by the daily EventBridge schedule: take today's backup
  (run key ``backup-YYYY-MM-DD``), apply the 30 day retention, then run any
  approved restore whose start was lost.
- ``{"job": "restore", "backupId": "<uuid>"}`` by the admin API right after a
  second Superadmin approves (run key ``restore-<backup id>``).
- ``{"job": "check"}`` by the deploy smoke test: validates the configuration
  and touches nothing.

Locally::

    uv run python -m cbpupsis_api_admin.backup_worker backup
    uv run python -m cbpupsis_api_admin.backup_worker restore <backup_id>
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import uuid
from typing import Any

from cbpupsis_api_admin.domains.superadmin_ops import service
from cbpupsis_api_admin.domains.superadmin_ops.storage import get_backup_storage
from cbpupsis_core.config import settings
from cbpupsis_core.logging import configure_logging
from cbpupsis_database.runtime import validate_runtime_engine
from cbpupsis_database.session import AsyncSessionLocal, engine
from cbpupsis_shared.outbox import notify_wakeup

logger = logging.getLogger(__name__)


async def run_job(job: str, backup_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Run one job in its own session and release the connections after."""
    if job == "check":
        return {
            "job": "check",
            "storageConfigured": bool(settings.backup_bucket),
            "restoreTargetConfigured": settings.restore_database_url is not None,
        }
    try:
        await validate_runtime_engine(engine, settings.audit_runtime_role)
        storage = get_backup_storage()
        async with AsyncSessionLocal() as db:
            if job == "backup":
                result = await service.run_scheduled_backup(db, storage)
                restores = await service.run_approved_restores(db, storage)
                if result.alerted:
                    await notify_wakeup(db)
                logger.info("superadmin_ops.backup_job", extra=result.model_dump())
                return {
                    "job": "backup",
                    **result.model_dump(mode="json"),
                    "restores": [r.model_dump(mode="json") for r in restores],
                }
            if job == "restore" and backup_id is not None:
                restore = await service.run_restore(db, storage, backup_id=backup_id)
                logger.info(
                    "superadmin_ops.restore_job", extra=restore.model_dump(mode="json")
                )
                return {"job": "restore", **restore.model_dump(mode="json")}
        raise ValueError(f"Unknown backup worker job: {job!r}")
    finally:
        # Each Lambda invocation runs its own event loop, and a pooled
        # connection bound to the previous one fails.
        await engine.dispose()


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point (EventBridge schedule, the admin API, smoke test)."""
    configure_logging()
    job = str(event.get("job") or "check")
    raw_id = event.get("backupId")
    backup_id = uuid.UUID(str(raw_id)) if raw_id else None
    return asyncio.run(run_job(job, backup_id))


def main(argv: list[str] | None = None) -> None:
    configure_logging()
    parser = argparse.ArgumentParser(prog="python -m cbpupsis_api_admin.backup_worker")
    parser.add_argument("job", choices=["backup", "restore", "check"])
    parser.add_argument("backup_id", nargs="?", type=uuid.UUID)
    args = parser.parse_args(argv)
    if args.job == "restore" and args.backup_id is None:
        parser.error("restore needs a backup_id")
    print(asyncio.run(run_job(args.job, args.backup_id)))


if __name__ == "__main__":
    main()
