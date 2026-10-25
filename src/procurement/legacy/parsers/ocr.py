"""Provider-independent OCR boundary.

The legacy pipeline never performs OCR itself. A deployment that wants scanned PDFs processed
supplies an :class:`OcrProvider`; without one, scanned PDFs get status ``ocr_required`` and no
records are fabricated.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class OcrTable:
    page: int  # 1-based
    rows: Sequence[Sequence[str | None]]  # first row is the header row


@dataclass(frozen=True)
class OcrResult:
    tables: Sequence[OcrTable]


class OcrProvider(Protocol):
    name: str
    version: str

    def extract_tables(self, path: Path, pages: Sequence[int]) -> OcrResult:
        """Return tables recognised on the given 1-based pages. Must not invent content: cells
        that cannot be read are returned as ``None``."""
        ...
