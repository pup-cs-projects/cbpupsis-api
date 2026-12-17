"""Where backups are written, read, and restored from.

The service talks to :class:`BackupStorage` only, so the rules (run keys, the
checksum gate, the restore target, the audit row) are tested against an
in-memory fake while the real adapter, :class:`S3PgDumpStorage`, is the only
code that runs ``pg_dump``, ``pg_restore``, or reaches S3.

The real adapter matches cbpupsis-infra: a private, encrypted bucket
(``BACKUP_BUCKET``) whose objects expire after 30 days, read and written by the
backup worker Lambda, whose image carries the PostgreSQL client tools.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import boto3

from cbpupsis_api_admin.domains.superadmin_ops.exceptions import (
    BackupChecksumMismatchError,
    BackupStorageNotConfiguredError,
    BackupToolError,
)
from cbpupsis_core.config import settings

logger = logging.getLogger(__name__)

#: Called with a percentage (0 to 100) as a restore advances.
ProgressCallback = Callable[[int], Awaitable[None]]

CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class StoredBackup:
    """A dump that was written and read back."""

    location: str
    size_bytes: int
    sha256: str


class BackupStorage(Protocol):
    """What the backup and restore jobs need from storage."""

    async def create_backup(self, *, source_url: str, name: str) -> StoredBackup:
        """Dump ``source_url`` and store it under ``name``."""
        ...

    async def checksum(self, location: str) -> str:
        """Return the stored file's SHA-256, as lowercase hex."""
        ...

    async def restore(
        self,
        location: str,
        *,
        target_url: str,
        expected_sha256: str,
        on_progress: ProgressCallback,
    ) -> None:
        """Restore into ``target_url``.

        Must check the SHA-256 against ``expected_sha256`` before it writes
        anything, raising :class:`BackupChecksumMismatchError` on a mismatch,
        and report ``on_progress(40)`` once the check passes (the service's
        ``CHECKSUM_VERIFIED_PROGRESS``), so the audit row can say it was checked.
        """
        ...

    async def delete(self, location: str) -> None:
        """Remove the stored file. Removing a missing file is not an error."""
        ...


def get_backup_storage() -> BackupStorage | None:
    """Return the configured storage, or ``None`` when BACKUP_BUCKET is unset.

    ``None`` rather than an error so endpoints that refuse before touching
    storage (403 DUAL_AUTH_SAME_ACTOR, 422 RESTORE_TARGET_FORBIDDEN) still
    answer with their own code on an environment without backups.
    """
    if not settings.backup_bucket:
        return None
    return S3PgDumpStorage(settings.backup_bucket)


def require_storage(storage: BackupStorage | None) -> BackupStorage:
    if storage is None:
        raise BackupStorageNotConfiguredError
    return storage


def libpq_connection(url: str) -> tuple[str, dict[str, str]]:
    """Turn an app URL into a libpq URL without its password, plus the env.

    The app's URL may name the asyncpg driver (``postgresql+asyncpg``) and use
    asyncpg's ``ssl=`` parameter; the PostgreSQL tools want ``postgresql`` and
    ``sslmode=``. The password goes in ``PGPASSWORD`` so it never appears in a
    process listing.
    """
    parts = urlsplit(url)
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "ssl":
            key = "sslmode"
        query.append((key, value))
    host = parts.hostname or ""
    netloc = host if ":" not in host else f"[{host}]"
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    env = {}
    if parts.password:
        env["PGPASSWORD"] = unquote(parts.password)
    return (
        urlunsplit(("postgresql", netloc, parts.path, urlencode(query), "")),
        env,
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


async def _run_tool(tool: str, *args: str, env: dict[str, str]) -> None:
    """Run a PostgreSQL client tool without a shell; raise on a non-zero exit."""
    process = await asyncio.create_subprocess_exec(
        tool,
        *args,
        env={**os.environ, **env},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        # The tool's output can name the host; it goes to the log only.
        logger.warning(
            "superadmin_ops.backup_tool_failed",
            extra={
                "tool": tool,
                "returncode": process.returncode,
                "stderr": stderr.decode(errors="replace")[-2000:],
            },
        )
        raise BackupToolError(f"{tool} exited with status {process.returncode}")


class S3PgDumpStorage:
    """``pg_dump`` custom-format archives in a private S3 bucket."""

    def __init__(self, bucket: str, *, client: Any = None) -> None:
        self.bucket = bucket
        self._client = client

    @functools.cached_property
    def client(self) -> Any:
        return self._client or boto3.client("s3")

    def _key(self, location: str) -> str:
        parts = urlsplit(location)
        if parts.scheme != "s3" or parts.netloc != self.bucket:
            raise ValueError("Backup location is not in the configured bucket")
        return parts.path.lstrip("/")

    async def create_backup(self, *, source_url: str, name: str) -> StoredBackup:
        url, env = libpq_connection(source_url)
        with tempfile.TemporaryDirectory(prefix="cbpupsis-backup-") as workdir:
            path = Path(workdir) / "backup.dump"
            await _run_tool(
                "pg_dump",
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                f"--file={path}",
                f"--dbname={url}",
                env=env,
            )
            digest = await asyncio.to_thread(_sha256_file, path)
            size = path.stat().st_size
            key = f"{name}.dump"
            await asyncio.to_thread(
                self.client.upload_file,
                str(path),
                self.bucket,
                key,
                ExtraArgs={
                    "ServerSideEncryption": "AES256",
                    "Metadata": {"sha256": digest},
                },
            )
        return StoredBackup(
            location=f"s3://{self.bucket}/{key}", size_bytes=size, sha256=digest
        )

    def _stream_sha256(self, key: str) -> str:
        digest = hashlib.sha256()
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        for chunk in body.iter_chunks(CHUNK_BYTES):
            digest.update(chunk)
        return digest.hexdigest()

    async def checksum(self, location: str) -> str:
        return await asyncio.to_thread(self._stream_sha256, self._key(location))

    async def restore(
        self,
        location: str,
        *,
        target_url: str,
        expected_sha256: str,
        on_progress: ProgressCallback,
    ) -> None:
        url, env = libpq_connection(target_url)
        with tempfile.TemporaryDirectory(prefix="cbpupsis-restore-") as workdir:
            path = Path(workdir) / "backup.dump"
            await asyncio.to_thread(
                self.client.download_file, self.bucket, self._key(location), str(path)
            )
            await on_progress(30)
            # The file that is restored is the file that is checked: a copy
            # verified earlier could have changed in the bucket since.
            if await asyncio.to_thread(_sha256_file, path) != expected_sha256:
                raise BackupChecksumMismatchError
            await on_progress(40)
            await _run_tool(
                "pg_restore",
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-privileges",
                "--single-transaction",
                "--exit-on-error",
                f"--dbname={url}",
                str(path),
                env=env,
            )
            await on_progress(95)

    async def delete(self, location: str) -> None:
        await asyncio.to_thread(
            self.client.delete_object, Bucket=self.bucket, Key=self._key(location)
        )
