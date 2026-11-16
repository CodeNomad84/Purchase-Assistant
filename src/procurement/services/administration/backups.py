"""On-demand logical database backups.

The API process runs ``pg_dump`` (custom format) into a private directory, never shelling out with
user-controlled arguments and never streaming the archive through an HTTP response. An in-process
lock serialises concurrent triggers and a ``flock`` on a private lock file extends that guarantee
across uvicorn workers; the oldest archives beyond ``BACKUP_RETENTION`` are pruned after every
successful run.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.schemas.administration import BackupOut

logger = logging.getLogger(__name__)

_NAME = re.compile(r"^procurement-\d{8}T\d{6}Z(?:-\d+)?\.dump$")


def _utc(stamp: datetime) -> datetime:
    return stamp.astimezone(UTC)


class BackupService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._dir = Path(settings.backup_dir)
        self._lock = asyncio.Lock()

    @property
    def directory(self) -> Path:
        return self._dir

    def list(self) -> list[BackupOut]:
        if not self._dir.is_dir():
            return []
        backups: list[BackupOut] = []
        for path in self._dir.iterdir():
            if not path.is_file() or _NAME.match(path.name) is None:
                continue
            stat = path.stat()
            backups.append(
                BackupOut(
                    filename=path.name,
                    size_bytes=stat.st_size,
                    created_at=_utc(datetime.fromtimestamp(stat.st_mtime)),
                )
            )
        return sorted(backups, key=lambda b: b.created_at, reverse=True)

    async def trigger(self) -> BackupOut:
        async with self._lock:
            return await self._run()

    async def _run(self) -> BackupOut:
        binary = shutil.which(self._settings.pg_dump_path)
        if binary is None:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "Backups are not configured: pg_dump is not available in this deployment.",
            )
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_fd = os.open(self._dir / ".backup.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            # Uvicorn may run several workers; an asyncio.Lock only covers this process. flock is
            # released automatically if the process dies, so a crash cannot wedge future backups.
            await asyncio.to_thread(fcntl.flock, lock_fd, fcntl.LOCK_EX)
            return await self._run_locked(binary)
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    async def _run_locked(self, binary: str) -> BackupOut:
        now = datetime.now(UTC)
        stamp = f"{now:%Y%m%dT%H%M%SZ}"
        final = self._dir / f"procurement-{stamp}.dump"
        counter = 1
        while final.exists():  # two runs inside the same second must not overwrite each other
            final = self._dir / f"procurement-{stamp}-{counter}.dump"
            counter += 1
        partial = final.with_suffix(".partial")
        dsn = self._settings.database_url.get_secret_value().replace(
            "postgresql+asyncpg://", "postgresql://", 1
        )
        args = [
            binary,
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "--dbname",
            dsn,
            "--file",
            str(partial),
        ]
        env = {**os.environ, "PGAPPNAME": "procurement-backup"}
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                _, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=self._settings.pg_dump_timeout_seconds
                )
            except TimeoutError as exc:
                proc.kill()
                with contextlib.suppress(ProcessLookupError):
                    await proc.wait()
                raise AppError(
                    ErrorCode.INTERNAL_ERROR, "The backup timed out; no archive was written."
                ) from exc
            if proc.returncode != 0:
                logger.error(
                    "pg_dump failed",
                    extra={
                        "returncode": proc.returncode,
                        "stderr": stderr[-2000:].decode(errors="replace"),
                    },
                )
                raise AppError(
                    ErrorCode.INTERNAL_ERROR, "The backup failed; no archive was written."
                )
            os.chmod(partial, 0o600)
            partial.replace(final)
        finally:
            with contextlib.suppress(FileNotFoundError):
                partial.unlink()
        self._prune()
        stat = final.stat()
        return BackupOut(
            filename=final.name,
            size_bytes=stat.st_size,
            created_at=_utc(datetime.fromtimestamp(stat.st_mtime)),
        )

    def _prune(self) -> None:
        backups = self.list()
        for stale in backups[self._settings.backup_retention :]:
            with contextlib.suppress(FileNotFoundError):
                (self._dir / stale.filename).unlink()
