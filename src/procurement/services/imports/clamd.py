"""ClamAV ``clamd`` adapter (INSTREAM protocol over TCP or a Unix socket).

Fail closed: every outcome other than an explicit ``OK`` reply is a rejection. A scanner that is
unreachable, slow, erroring or answering nonsense is reported as *unavailable* - never as clean.
Public error messages never include scanner output, signature names or file contents; the
signature name (sanitised) goes to the server log / audit trail only.
"""

import asyncio
import contextlib
import logging
import re
import struct
from pathlib import Path
from typing import Literal

from procurement.core.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)

CHUNK_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4096
_FOUND = re.compile(r"^stream: (?P<name>.{1,200}) FOUND$")
_SAFE_SIGNATURE = re.compile(r"[^A-Za-z0-9._\-/]")

UNAVAILABLE = AppError(
    ErrorCode.MALWARE_SCAN_UNAVAILABLE,
    "The file could not be scanned for malware right now. Nothing was stored; please retry later.",
)


class ScanOutcome(Exception):
    """Internal: carries a sanitised signature for logs/audit; never shown to clients."""

    def __init__(self, signature: str) -> None:
        super().__init__(signature)
        self.signature = signature


def parse_address(address: str) -> tuple[str, int] | str:
    """``host:port`` -> (host, port); ``unix:/path`` -> path."""
    if address.startswith("unix:"):
        return address.removeprefix("unix:")
    host, _, port = address.rpartition(":")
    if not host or not port.isdigit() or not (0 < int(port) < 65536):
        raise ValueError("CLAMD_ADDRESS must be host:port or unix:/path")
    return host, int(port)


def sanitize_signature(name: str) -> str:
    return _SAFE_SIGNATURE.sub("_", name)[:100] or "unknown"


class ClamdScanner:
    name = "clamd"

    def __init__(
        self,
        address: str,
        *,
        connect_timeout: float = 3.0,
        scan_timeout: float = 30.0,
    ) -> None:
        self._target = parse_address(address)
        self._connect_timeout = connect_timeout
        self._scan_timeout = scan_timeout

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if isinstance(self._target, tuple):
            opener = asyncio.open_connection(*self._target)
        else:
            opener = asyncio.open_unix_connection(self._target)
        return await asyncio.wait_for(opener, self._connect_timeout)

    async def _command(self, path: Path | None) -> str:
        reader, writer = await self._open()
        try:
            if path is None:
                writer.write(b"zPING\0")
            else:
                writer.write(b"zINSTREAM\0")
                with path.open("rb") as handle:
                    while chunk := handle.read(CHUNK_BYTES):
                        writer.write(struct.pack("!I", len(chunk)) + chunk)
                        await writer.drain()
                writer.write(struct.pack("!I", 0))
            await writer.drain()
            reply = await reader.readuntil(b"\0")
            if len(reply) > MAX_REPLY_BYTES:
                raise ValueError("oversized reply")
            return reply.rstrip(b"\0\n").decode("utf-8", errors="replace")
        finally:
            writer.close()
            with contextlib.suppress(OSError):  # peer already gone
                await writer.wait_closed()

    async def ping(self) -> bool:
        try:
            reply = await asyncio.wait_for(self._command(None), self._scan_timeout)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return False
        return reply == "PONG"

    async def scan(self, path: Path) -> Literal["clean"]:
        """Return ``"clean"``; raise ``MALWARE_DETECTED`` or ``MALWARE_SCAN_UNAVAILABLE``."""
        try:
            reply = await asyncio.wait_for(self._command(path), self._scan_timeout)
        except TimeoutError:
            logger.error("malware scan timed out")
            raise UNAVAILABLE from None
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError) as exc:
            logger.error("malware scanner unavailable", extra={"error": type(exc).__name__})
            raise UNAVAILABLE from exc
        if reply == "stream: OK":
            return "clean"
        found = _FOUND.match(reply)
        if found:
            signature = sanitize_signature(found.group("name"))
            logger.warning("malware detected", extra={"signature": signature})
            raise AppError(
                ErrorCode.MALWARE_DETECTED,
                "The file was rejected because it may contain malware.",
            ) from ScanOutcome(signature)
        # "... ERROR" (incl. INSTREAM size limit exceeded), or anything unrecognised.
        logger.error("malware scanner returned an unusable reply")
        raise UNAVAILABLE
