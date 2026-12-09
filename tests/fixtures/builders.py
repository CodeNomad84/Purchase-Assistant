"""Deterministic generators for spreadsheet and PDF fixtures."""

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

HEADER = [
    "Inquiry Ref",
    "Line",
    "Description",
    "Qty",
    "UoM",
    "Target Price",
    "Currency",
    "Needed By",
    "Supplier",
]
GOOD_ROWS: list[list[object]] = [
    ["RFQ-2001", 1, "Hex bolt M8x40", 1200, "pcs", 0.12, "EUR", date(2026, 3, 1), "Acme GmbH"],
    ["RFQ-2001", 2, "Washer M8", 500, "pcs", 0.02, "EUR", date(2026, 3, 1), "Acme GmbH"],
    ["RFQ-2002", 1, "Steel plate 5mm", 10, "kg", 12.5, "EUR", date(2026, 3, 15), "Beta Metals"],
]


def make_xlsx(
    path: Path, rows: Sequence[Sequence[object]] = GOOD_ROWS, *, hidden_sheet: bool = False
) -> Path:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Lines"
    ws.append(HEADER)
    for row in rows:
        ws.append(list(row))
    if hidden_sheet:
        other = wb.create_sheet("Secret")
        other.append(["x"])
        other.sheet_state = "hidden"
    wb.save(path)
    return path


def make_text_pdf(path: Path, rows: Sequence[Sequence[str]] | None = None) -> Path:
    data = [HEADER[:7]] + [
        list(r)
        for r in (
            rows
            or [
                ["RFQ-3001", "1", "Hex bolt M8x40", "1200", "pcs", "0.12", "EUR"],
                ["RFQ-3001", "2", "Washer M8", "500", "pcs", "0.02", "EUR"],
            ]
        )
    ]
    table = Table(data)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(str(path), pagesize=A4, invariant=1).build([table])
    return path


def make_docx(
    path: Path,
    rows: Sequence[Sequence[str]] | None = None,
    *,
    paragraphs: Sequence[str] = (
        "Quotation No: Q-7001",
        "Supplier: Acme GmbH",
        "Date: 2026-03-01",
    ),
    second_table: bool = False,
    tables: bool = True,
) -> Path:
    """A Word file shaped like a real one: letterhead paragraphs above a table of items."""
    from docx import Document

    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if not tables:
        document.save(str(path))
        return path
    data = list(
        rows
        or [
            list(HEADER[:7]),
            ["RFQ-4001", "1", "Hex bolt M8x40", "1200", "pcs", "0.12", "EUR"],
            ["RFQ-4001", "2", "Washer M8", "500", "pcs", "0.02", "EUR"],
        ]
    )
    table = document.add_table(rows=len(data), cols=len(data[0]))
    for row_index, row in enumerate(data):
        for col_index, value in enumerate(row):
            table.cell(row_index, col_index).text = str(value)
    if second_table:
        other = document.add_table(rows=2, cols=2)
        other.cell(0, 0).text = "Note"
        other.cell(0, 1).text = "Value"
        other.cell(1, 0).text = "Incoterm"
        other.cell(1, 1).text = "DAP"
    document.save(str(path))
    return path


def make_xls(
    path: Path,
    rows: Sequence[Sequence[object]] | None = None,
    *,
    header: Sequence[str] | None = None,
    preamble: Sequence[Sequence[object]] = (),
    hidden_sheet: bool = False,
) -> Path:
    """A legacy BIFF (``.xls``) workbook. Written with xlwt: xlrd is read-only by design.

    Date/datetime values get an explicit cell format, otherwise BIFF stores them as bare serial
    numbers and the parser (correctly) reads a number instead of a date.
    """
    from datetime import date, datetime

    import xlwt

    book = xlwt.Workbook(encoding="utf-8")
    dates = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    sheet = book.add_sheet("Lines")

    def write(row_index: int, row: Sequence[object]) -> None:
        for col, value in enumerate(row):
            if isinstance(value, date | datetime) and value is not None:
                sheet.write(row_index, col, value, dates)
            elif value is None:
                continue
            else:
                sheet.write(row_index, col, value)

    for row_index, row in enumerate(preamble):
        write(row_index, row)
    offset = len(preamble)
    for col, title in enumerate(list(header) if header is not None else HEADER):
        sheet.write(offset, col, title)
    for row_index, row in enumerate(rows if rows is not None else GOOD_ROWS, start=offset + 1):
        write(row_index, row)
    if hidden_sheet:
        secret = book.add_sheet("Secret")
        secret.write(0, 0, "x")
        secret.visibility = 1  # 1 = hidden
    book.save(str(path))
    return path


def make_xlsx_with_preamble(
    path: Path, preamble: Sequence[Sequence[object]], rows: Sequence[Sequence[object]]
) -> Path:
    """Rows above the header (title, reference, addresses), then the real table."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Lines"
    for row in preamble:
        ws.append(list(row))
    ws.append(HEADER[:7])
    for row in rows:
        ws.append(list(row))
    wb.save(path)
    return path


def make_scanned_pdf(path: Path) -> Path:
    """Image-only PDF: no text layer, so it requires OCR."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 120), "white")
    ImageDraw.Draw(image).text((10, 50), "RFQ-9999 1 Bolt 100 pcs", fill="black")
    pdf = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    pdf.drawImage(ImageReader(image), 50, 600, width=400, height=120)
    pdf.save()
    return path
