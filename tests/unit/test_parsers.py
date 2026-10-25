from collections.abc import Sequence
from pathlib import Path

from procurement.legacy.models import FileStatus, ParseOptions
from procurement.legacy.parsers.csv_parser import CsvParser
from procurement.legacy.parsers.ocr import OcrResult, OcrTable
from procurement.legacy.parsers.pdf_parser import PdfParser
from procurement.legacy.parsers.xlsx_parser import XlsxParser
from procurement.legacy.validate import validate_records
from tests.fixtures.builders import GOOD_ROWS, make_scanned_pdf, make_text_pdf, make_xlsx

FIXTURES = Path(__file__).parent.parent / "fixtures"
SHA = "b" * 64


def parse(parser, path: Path, **opts):  # type: ignore[no-untyped-def]
    return parser.parse(path, file_sha256=SHA, source_path=path.name, options=ParseOptions(**opts))


# ---------------------------------------------------------------- CSV


def test_csv_fixture_parses_all_rows_with_provenance() -> None:
    result = parse(CsvParser(), FIXTURES / "legacy_lines.csv")
    assert result.status is FileStatus.PARSED
    assert len(result.records) == 6
    first = result.records[0]
    assert (first.table, first.row, first.ordinal) == ("csv", 2, 1)  # header is row 1
    assert first.raw_fields["Description"] == "Hex bolt M8x40"
    assert first.file_sha256 == SHA
    assert result.records[2].raw_fields["Target Price"] == "1.234,50"  # raw kept un-normalized


def test_csv_semicolon_and_latin1_explicit_options(tmp_path: Path) -> None:
    path = tmp_path / "de.csv"
    path.write_bytes("Inquiry Ref;Description;Qty\nRFQ-1;Schraube Größe M8;10\n".encode("latin-1"))
    result = parse(CsvParser(), path, encoding="latin-1", delimiter=";")
    assert result.records[0].raw_fields == {
        "Inquiry Ref": "RFQ-1",
        "Description": "Schraube Größe M8",
        "Qty": "10",
    }


def test_csv_wrong_encoding_fails_loudly_instead_of_mojibake(tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_bytes("Inquiry Ref,Description\nRFQ-1,Größe\n".encode("latin-1"))
    result = parse(CsvParser(), path)  # default utf-8-sig
    assert result.status is FileStatus.FAILED
    assert result.records == []
    assert result.errors[0].code == "ENCODING_ERROR"


def test_csv_unknown_encoding_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text("a,b\n1,2\n")
    assert parse(CsvParser(), path, encoding="no-such-codec").errors[0].code == "ENCODING_UNKNOWN"


def test_csv_malformed_rows_are_kept_with_issues_and_blank_rows_counted(tmp_path: Path) -> None:
    path = tmp_path / "m.csv"
    path.write_text(
        "Inquiry Ref,Description,Qty\nRFQ-1,Bolt\n\nRFQ-2,Nut,5,EXTRA\nRFQ-3,Washer,7\n"
    )
    result = parse(CsvParser(), path)
    assert result.blank_rows_skipped == 1
    assert [len(r.parse_issues) for r in result.records] == [1, 1, 0]
    short, long_, ok = result.records
    assert short.parse_issues[0].code == "ROW_WIDTH_MISMATCH"
    assert short.raw_fields["Qty"] is None
    assert long_.raw_fields["__extra_1"] == "EXTRA"  # surplus cell preserved, not dropped
    assert ok.row == 5  # physical row numbers survive blank rows


def test_csv_nul_character_is_flagged_not_stored(tmp_path: Path) -> None:
    path = tmp_path / "n.csv"
    path.write_bytes(b"Inquiry Ref,Description,Qty\nRFQ-1,Bo\x00lt,5\n")
    [record] = parse(CsvParser(), path).records
    assert "\x00" not in str(record.raw_fields)
    assert record.parse_issues[0].code == "INVALID_CONTROL_CHARACTER"
    [validated] = validate_records([record])
    assert validated.status == "quarantined"


def test_csv_empty_file_fails(tmp_path: Path) -> None:
    path = tmp_path / "e.csv"
    path.write_text("\n\n")
    assert parse(CsvParser(), path).status is FileStatus.FAILED


def test_csv_unterminated_quote_stops_with_flagged_record(tmp_path: Path) -> None:
    path = tmp_path / "q.csv"
    path.write_text('Inquiry Ref,Description,Qty\nRFQ-1,"Bolt,5\n')
    result = parse(CsvParser(), path)
    assert result.status is FileStatus.PARSED_WITH_ERRORS
    assert any(e.code == "CSV_PARSE_ERROR" for e in result.errors)
    assert any(i.code == "CSV_PARSE_ERROR" for r in result.records for i in r.parse_issues)


# ---------------------------------------------------------------- XLSX


def test_xlsx_values_types_and_provenance(tmp_path: Path) -> None:
    result = parse(XlsxParser(), make_xlsx(tmp_path / "a.xlsx"))
    assert result.status is FileStatus.PARSED
    assert len(result.records) == len(GOOD_ROWS)
    first = result.records[0]
    assert (first.table, first.row) == ("Lines", 2)
    assert first.raw_fields["Qty"] == "1200"
    assert first.raw_fields["Target Price"] == "0.12"
    assert first.raw_fields["Needed By"] == "2026-03-01T00:00:00"
    assert first.cell_types["Needed By"] == "datetime"
    assert first.cell_types["Qty"] == "int"
    validated = validate_records(result.records)
    assert [v.status for v in validated] == ["valid"] * 3
    assert validated[0].normalized is not None
    assert str(validated[0].normalized.needed_by) == "2026-03-01"


def test_xlsx_excess_precision_is_quarantined_not_rounded(tmp_path: Path) -> None:
    rows = [["RFQ-1", 1, "Bolt", 5, "pcs", 0.123456, "EUR", None, None]]
    result = parse(XlsxParser(), make_xlsx(tmp_path / "f.xlsx", rows))
    assert result.records[0].raw_fields["Target Price"] == "0.123456"
    [v] = validate_records(result.records)
    assert v.status == "quarantined"
    assert {i.code for i in v.issues} == {"PRECISION_EXCEEDED"}


def test_xlsx_hidden_sheet_is_reported_not_silently_ignored(tmp_path: Path) -> None:
    result = parse(XlsxParser(), make_xlsx(tmp_path / "h.xlsx", hidden_sheet=True))
    assert result.status is FileStatus.PARSED_WITH_ERRORS
    assert [e.code for e in result.errors] == ["SHEET_NOT_PROCESSED"]
    assert {r.table for r in result.records} == {"Lines"}


def test_xlsx_corrupt_file_is_failed_status(tmp_path: Path) -> None:
    path = tmp_path / "bad.xlsx"
    path.write_bytes(b"this is not a zip file")
    result = parse(XlsxParser(), path)
    assert result.status is FileStatus.FAILED
    assert result.errors[0].code == "XLSX_UNREADABLE"


# ---------------------------------------------------------------- PDF


def test_text_pdf_tables_become_records(tmp_path: Path) -> None:
    result = parse(PdfParser(), make_text_pdf(tmp_path / "t.pdf"))
    assert result.status is FileStatus.PARSED
    assert [r.raw_fields["Description"] for r in result.records] == ["Hex bolt M8x40", "Washer M8"]
    assert result.records[0].table == "page1-table1"
    assert result.records[0].row == 2
    assert [v.status for v in validate_records(result.records)] == ["valid", "valid"]


def test_scanned_pdf_reports_ocr_required_and_fabricates_nothing(tmp_path: Path) -> None:
    result = parse(PdfParser(), make_scanned_pdf(tmp_path / "scan.pdf"))
    assert result.status is FileStatus.OCR_REQUIRED
    assert result.records == []
    assert result.errors[0].code == "OCR_REQUIRED"


class FakeOcr:
    """Boundary double for an OCR service (the database is never faked)."""

    name = "fake-ocr"
    version = "0.0.1"

    def __init__(self) -> None:
        self.calls: list[Sequence[int]] = []

    def extract_tables(self, path: Path, pages: Sequence[int]) -> OcrResult:
        self.calls.append(pages)
        return OcrResult(
            tables=[
                OcrTable(
                    page=1,
                    rows=[["Inquiry Ref", "Description", "Qty"], ["RFQ-9999", "Bolt", "100"]],
                )
            ]
        )


def test_configured_ocr_provider_is_used_and_output_is_marked(tmp_path: Path) -> None:
    ocr = FakeOcr()
    result = parse(PdfParser(ocr), make_scanned_pdf(tmp_path / "scan.pdf"))
    assert ocr.calls == [[1]]
    assert result.parser_name == "legacy-pdf-text+fake-ocr"
    assert result.status is FileStatus.PARSED_WITH_ERRORS
    [record] = result.records
    assert record.raw_fields["Description"] == "Bolt"
    assert [i.code for i in record.parse_issues] == ["OCR_DERIVED"]
    assert [v.status for v in validate_records(result.records)] == ["valid"]  # warning only


def test_pdf_without_tables_is_unsupported(tmp_path: Path) -> None:
    from reportlab.pdfgen import canvas

    path = tmp_path / "prose.pdf"
    pdf = canvas.Canvas(str(path), invariant=1)
    pdf.drawString(72, 700, "This purchase request is written as free prose with no table.")
    pdf.save()
    result = parse(PdfParser(), path)
    assert result.status is FileStatus.UNSUPPORTED
    assert result.errors[0].code == "PDF_NO_TABLES"
    assert result.records == []


def test_corrupt_pdf_is_failed_without_leaking_content(tmp_path: Path) -> None:
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"%PDF-1.4 garbage")
    result = parse(PdfParser(), path)
    assert result.status is FileStatus.FAILED
    assert result.errors[0].code == "PDF_UNREADABLE"
