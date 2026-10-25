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


def make_scanned_pdf(path: Path) -> Path:
    """Image-only PDF: no text layer, so it requires OCR."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 120), "white")
    ImageDraw.Draw(image).text((10, 50), "RFQ-9999 1 Bolt 100 pcs", fill="black")
    pdf = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    pdf.drawImage(ImageReader(image), 50, 600, width=400, height=120)
    pdf.save()
    return path
