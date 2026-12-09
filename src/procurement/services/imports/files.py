"""Upload safety: private storage, size/type/content checks, scanner hook, CSV sniffing."""

import hashlib
import logging
import re
import uuid
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.legacy.models import FileKind, ParseOptions

logger = logging.getLogger(__name__)

ALLOWED_SUFFIXES: Final = {
    ".csv": FileKind.CSV,
    ".xlsx": FileKind.XLSX,
    ".xls": FileKind.XLS,
    ".docx": FileKind.DOCX,
    ".pdf": FileKind.PDF,
    ".png": FileKind.IMAGE,
    ".jpg": FileKind.IMAGE,
    ".jpeg": FileKind.IMAGE,
}
MEDIA_TYPES: Final = {
    FileKind.CSV: "text/csv",
    FileKind.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FileKind.XLS: "application/vnd.ms-excel",
    FileKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    FileKind.PDF: "application/pdf",
    FileKind.IMAGE: "image/*",
}
ENCODINGS: Final = ("utf-8-sig", "utf-16", "cp1252", "latin-1")
DELIMITERS: Final = (",", ";", "\t", "|")
CHUNK: Final = 1 << 20
SNIFF_BYTES: Final = 8192
MAX_ZIP_ENTRIES: Final = 10_000
MAX_ZIP_UNCOMPRESSED: Final = 250 * 1024 * 1024
_UNSAFE_NAME = re.compile(r"[^\w.\- ()]+", re.UNICODE)


def safe_display_name(filename: str) -> str:
    """Label only (never used as a path): basename, no control/path characters, bounded."""
    base = re.split(r"[\\/]", filename)[-1]
    cleaned = _UNSAFE_NAME.sub("_", base).strip(" .") or "upload"
    return cleaned[:200]


def kind_for(filename: str) -> FileKind:
    suffix = Path(filename).suffix.lower()
    kind = ALLOWED_SUFFIXES.get(suffix)
    if kind is None:
        raise AppError(
            ErrorCode.UNSUPPORTED_FILE_TYPE,
            f"Unsupported file type '{suffix or 'none'}'. Upload PDF, XLSX, XLS, CSV, DOCX, "
            "PNG or JPEG.",
        )
    return kind


@dataclass(frozen=True)
class StoredFile:
    uri: str
    sha256: str
    size_bytes: int


class FileStorage(Protocol):
    async def save(
        self,
        organization_id: uuid.UUID,
        chunks: AsyncIterator[bytes],
        kind: FileKind,
        max_bytes: int,
        inspect: Callable[[Path], Awaitable[object]] | None = None,
    ) -> tuple[StoredFile, Path]: ...

    def path_for(self, uri: str) -> Path: ...

    def discard(self, uri: str) -> None: ...


class LocalFileStorage:
    """Content-addressed files under a private root: ``<root>/<org>/<sha256>.<ext>``.

    The root must not be served by any web server. Names derive only from the hash.
    """

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    async def save(
        self,
        organization_id: uuid.UUID,
        chunks: AsyncIterator[bytes],
        kind: FileKind,
        max_bytes: int,
        inspect: Callable[[Path], Awaitable[object]] | None = None,
    ) -> tuple[StoredFile, Path]:
        """Stream to a private temp file, validate, run ``inspect`` (the malware scan) and only
        THEN move it into the store: a rejected file is never persisted or parsed."""
        tmp_dir = self._root / "_incoming"
        tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = tmp_dir / uuid.uuid4().hex
        digest = hashlib.sha256()
        size = 0
        try:
            with tmp.open("wb") as handle:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > max_bytes:
                        raise AppError(
                            ErrorCode.FILE_TOO_LARGE,
                            f"File exceeds the {max_bytes // (1024 * 1024)} MB limit.",
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            if size == 0:
                raise AppError(ErrorCode.FILE_CONTENT_MISMATCH, "The file is empty.")
            validate_signature(tmp, kind)
            if inspect is not None:
                await inspect(tmp)
            sha = digest.hexdigest()
            uri = f"{organization_id}/{sha}.{kind.value}"
            final = self.path_for(uri)
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if final.exists():
                tmp.unlink()
            else:
                tmp.replace(final)
            return StoredFile(uri, sha, size), final
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def path_for(self, uri: str) -> Path:
        path = (self._root / uri).resolve()
        if not path.is_relative_to(self._root):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Invalid storage reference.")
        return path

    def discard(self, uri: str) -> None:
        self.path_for(uri).unlink(missing_ok=True)


MAX_COMPRESSION_RATIO: Final = 200  # legitimate spreadsheet XML compresses far less than this
RATIO_FLOOR_BYTES: Final = 1 << 20  # ratios of tiny entries are meaningless


def _suspicious_entry(info: zipfile.ZipInfo) -> bool:
    """Encrypted entries, absolute/parent paths, or an extreme compression ratio (zip bomb)."""
    name = info.filename
    if info.flag_bits & 0x1 or name.startswith(("/", "\\")) or ".." in Path(name).parts:
        return True
    return (
        info.file_size > RATIO_FLOOR_BYTES
        and info.file_size / max(info.compress_size, 1) > MAX_COMPRESSION_RATIO
    )


OLE2_MAGIC: Final = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PNG_MAGIC: Final = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC: Final = b"\xff\xd8\xff"


def validate_signature(path: Path, kind: FileKind) -> None:
    """Reject files whose content does not match their extension; bound archive expansion."""
    with path.open("rb") as handle:
        head = handle.read(SNIFF_BYTES)
    mismatch = AppError(
        ErrorCode.FILE_CONTENT_MISMATCH,
        f"The file content does not look like a valid {kind.value.upper()} file.",
    )
    if kind is FileKind.PDF:
        if not head.startswith(b"%PDF-"):
            raise mismatch
    elif kind is FileKind.IMAGE:
        if not head.startswith((PNG_MAGIC, JPEG_MAGIC)):
            raise mismatch
    elif kind is FileKind.XLS:
        # .xlsx renamed to .xls (and vice versa) is a common, confusing mistake: reject the OOXML
        # zip here so the reader is never handed a format it cannot open.
        if not head.startswith(OLE2_MAGIC):
            raise mismatch
    elif kind in (FileKind.XLSX, FileKind.DOCX):
        required = "xl/workbook.xml" if kind is FileKind.XLSX else "word/document.xml"
        if not head.startswith(b"PK\x03\x04") or not zipfile.is_zipfile(path):
            raise mismatch
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = {i.filename for i in infos}
            if "[Content_Types].xml" not in names or required not in names:
                raise mismatch
            if (
                len(infos) > MAX_ZIP_ENTRIES
                or sum(i.file_size for i in infos) > MAX_ZIP_UNCOMPRESSED
                or any(_suspicious_entry(i) for i in infos)
            ):
                raise AppError(
                    ErrorCode.FILE_CONTENT_MISMATCH,
                    "The file expands to an unsafe size and was rejected.",
                )
    else:  # CSV: text only. UTF-16 BOMs are legitimate; otherwise NUL bytes mean binary.
        if head.startswith((b"\xff\xfe", b"\xfe\xff")):
            return
        if b"\x00" in head or head.startswith((b"%PDF-", b"PK\x03\x04", OLE2_MAGIC, PNG_MAGIC)):
            raise mismatch



ScanStatus = Literal["clean", "not_configured", "skipped"]


class MalwareScanner(Protocol):
    name: str

    async def scan(self, path: Path) -> ScanStatus:
        """Return ``clean``. Raise ``MALWARE_DETECTED`` for an infected file and
        ``MALWARE_SCAN_UNAVAILABLE`` if no trustworthy verdict could be obtained (never "clean")."""
        ...


class NotConfiguredScanner:
    """Local development only: no scanning happens, and the preview says so. ``Settings``
    refuses staging/production without a real scanner, so this cannot be used there."""

    name = "none"

    async def scan(self, path: Path) -> ScanStatus:
        return "not_configured"


class DisabledScanner:
    """Operator kill switch (``MALWARE_SCAN_ENABLED=false``): uploads are accepted without a
    malware verdict and every skipped scan is logged for the audit trail. Extension, size,
    content and archive checks still run in ``LocalFileStorage.save`` - this only waives the
    verdict, never the file policy."""

    name = "disabled"

    async def scan(self, path: Path) -> ScanStatus:
        # Structured warning: the JSON formatter emits the message as ``event``. No file name or
        # content is logged - only the size, which is enough to correlate with the upload audit.
        logger.warning(
            "malware_scan_skipped",
            extra={"scanner": self.name, "size_bytes": path.stat().st_size},
        )
        return "skipped"


def build_scanner(settings: Settings) -> MalwareScanner:
    if not settings.malware_scan_enabled:
        return DisabledScanner()
    if settings.clamd_address:
        from procurement.services.imports.clamd import ClamdScanner

        return ClamdScanner(
            settings.clamd_address,
            connect_timeout=settings.clamd_connect_timeout_seconds,
            scan_timeout=settings.clamd_scan_timeout_seconds,
        )
    return NotConfiguredScanner()


def detect_csv_options(path: Path, encoding: str | None) -> ParseOptions:
    """Encoding: explicit choice, else BOM-based, else UTF-8. Delimiter: most frequent candidate
    in the header line. Both are shown to the user and recorded on the import job."""
    if encoding is not None and encoding not in ENCODINGS:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Unsupported encoding.")
    head = path.read_bytes()[:SNIFF_BYTES]
    chosen = encoding or ("utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    try:
        first_line = next(
            (ln for ln in head.decode(chosen, errors="ignore").splitlines() if ln.strip()), ""
        )
    except LookupError:
        first_line = ""
    counts = {d: first_line.count(d) for d in DELIMITERS}
    best = max(DELIMITERS, key=lambda d: (counts[d], d == ","))
    return ParseOptions(encoding=chosen, delimiter=best if counts[best] else ",")
