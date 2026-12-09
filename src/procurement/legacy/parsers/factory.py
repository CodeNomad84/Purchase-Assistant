"""One place that decides which parser reads a file kind.

Catalog imports, quotation imports, request items and the smart detector all come through here, so
supporting a new format is a single change. ``header_score`` is optional: without it a tabular
file's first non-empty row is its header (the historical behaviour), with it the header row is
detected, so a title/address block above the table does not become the column names.
"""

from procurement.legacy.models import FileKind
from procurement.legacy.parsers.base import FileParser
from procurement.legacy.parsers.csv_parser import CsvParser
from procurement.legacy.parsers.docx_parser import DocxParser
from procurement.legacy.parsers.header import HeaderScore
from procurement.legacy.parsers.ocr import OcrProvider
from procurement.legacy.parsers.pdf_parser import PdfParser
from procurement.legacy.parsers.xls_parser import XlsParser
from procurement.legacy.parsers.xlsx_parser import XlsxParser

__all__ = ["TABULAR_KINDS", "NoDeterministicParser", "parser_for"]

# Kinds that hold a recognisable header row and cell grid.
TABULAR_KINDS = frozenset({FileKind.CSV, FileKind.XLSX, FileKind.XLS, FileKind.DOCX})


class NoDeterministicParser(LookupError):
    """No deterministic reader exists for this kind (a scan can only be read by a vision model)."""


def parser_for(
    kind: FileKind, *, header_score: HeaderScore | None = None, ocr: OcrProvider | None = None
) -> FileParser:
    """Return the parser for ``kind``; raise :class:`NoDeterministicParser` for image-only input."""
    if kind is FileKind.CSV:
        return CsvParser(header_score)
    if kind is FileKind.XLSX:
        return XlsxParser(header_score)
    if kind is FileKind.XLS:
        return XlsParser(header_score)
    if kind is FileKind.DOCX:
        return DocxParser(header_score)
    if kind is FileKind.PDF:
        return PdfParser(ocr, header_score)
    raise NoDeterministicParser(
        f"no deterministic parser for '{kind.value}': a scanned image needs a vision model"
    )
