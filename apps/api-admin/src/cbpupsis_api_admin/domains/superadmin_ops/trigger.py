"""Start an approved restore on the backup worker Lambda.

The admin API cannot run ``pg_restore`` itself (its image has no PostgreSQL
tools and its requests time out at 30 seconds), so after the approval commits
it invokes the backup worker asynchronously, the way the outbox nudge does.

Like the nudge, a failed invocation is logged and swallowed: the approval is
already committed, and the worker's daily run picks up every approved restore
it finds (``service.run_approved_restores``). Locally and in tests
``BACKUP_WORKER_FUNCTION_NAME`` is unset and nothing is invoked; run
``python -m cbpupsis_api_admin.backup_worker restore <backup_id>``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import uuid
from typing import Any

import boto3
from botocore.config import Config

from cbpupsis_core.config import settings

logger = logging.getLogger(__name__)

INVOKE_TIMEOUT_SECONDS = 2


@functools.cache
def _lambda_client() -> Any:
    """One client per process, built on first use so tests never reach AWS."""
    return boto3.client(
        "lambda",
        config=Config(
            connect_timeout=INVOKE_TIMEOUT_SECONDS,
            read_timeout=INVOKE_TIMEOUT_SECONDS,
            retries={"max_attempts": 1, "mode": "standard"},
        ),
    )


def _invoke(function_name: str, backup_id: uuid.UUID) -> None:
    payload = json.dumps({"job": "restore", "backupId": str(backup_id)})
    _lambda_client().invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=payload.encode(),
    )


async def start_restore(backup_id: uuid.UUID) -> bool:
    """Ask the backup worker to run the restore. Returns whether it was asked."""
    function_name = settings.backup_worker_function_name
    if not function_name:
        return False
    try:
        await asyncio.to_thread(_invoke, function_name, backup_id)
    except Exception:  # the daily run is the fallback
        logger.warning(
            "superadmin_ops.restore_start_failed; the next backup run will start it",
            extra={"backup_id": str(backup_id)},
            exc_info=True,
        )
        return False
    return True
