"""Synthetic English/international catalog sheet (USD, EUR, GBP) for tests and manual demos.

All data is fictional. Supplier names match the seeded demo suppliers, except "Meridian Components
LLC", which is deliberately unknown: its quote must be held back, never auto-created.
Regenerate the committed files with ``.venv/bin/python -m tests.fixtures.intl_demo demo_data``.
"""

import io
import sys
from datetime import date
from pathlib import Path

from openpyxl import Workbook

HEADERS = [
    "Product Name",
    "Part Number",
    "Manufacturer",
    "Category",
    "UoM",
    "Supplier",
    "Unit Price",
    "Currency",
    "MOQ",
    "Lead Time (days)",
    "Quote Date",
]

HALDEN = "Halden Safety Supply Ltd"
SUNRISE = "Sunrise Industrial Trading"
TESSLER = "Tessler Hydraulics Inc."
CORVIN = "Corvin Packaging Solutions"
ARDENT = "Ardent Tools & Equipment"
GLOVES = "Nitrile gloves, size L"

ROWS: list[list[str]] = [
    # 1-2: one product, two seeded suppliers, GBP and USD (never converted or compared)
    [
        GLOVES,
        "DM-GL-NIT-L",
        "Halden Safety",
        "Safety",
        "box",
        HALDEN,
        "18.40",
        "GBP",
        "10",
        "5",
        "2026-09-10",
    ],
    [
        GLOVES,
        "DM-GL-NIT-L",
        "Halden Safety",
        "Safety",
        "box",
        SUNRISE,
        "21.90",
        "USD",
        "50",
        "30",
        "2026-09-11",
    ],
    # 3-5: EUR / USD / EUR quotes from seeded suppliers
    [
        "Anti-fog safety goggles",
        "DM-SG-AF",
        "Halden Safety",
        "Safety",
        "pcs",
        HALDEN,
        "6.75",
        "EUR",
        "20",
        "5",
        "2026-09-10",
    ],
    [
        'Hydraulic hose 1/2" 10 m',
        "DM-HH-12-10",
        "Tessler Hydraulics",
        "Hydraulics",
        "pcs",
        TESSLER,
        "84.00",
        "USD",
        "5",
        "14",
        "2026-09-12",
    ],
    [
        "Pallet wrap film 500 mm",
        "DM-PW-500",
        "Corvin Packaging",
        "Packaging",
        "roll",
        CORVIN,
        "9.20",
        "EUR",
        "100",
        "7",
        "2026-09-12",
    ],
    # 6: exact duplicate of row 1 -> skipped
    [
        GLOVES,
        "DM-GL-NIT-L",
        "Halden Safety",
        "Safety",
        "box",
        HALDEN,
        "18.40",
        "GBP",
        "10",
        "5",
        "2026-09-10",
    ],
    # 7: unknown supplier -> product imported, quote held back for review, supplier NOT created
    [
        "Cable gland M20",
        "DM-CG-M20",
        "Voltaris",
        "Electrical",
        "pcs",
        "Meridian Components LLC",
        "0.85",
        "USD",
        "500",
        "10",
        "2026-09-13",
    ],
    # 8: missing required product name -> rejected
    ["", "DM-XX-1", "Nobody", "Misc", "pcs", ARDENT, "1.00", "USD", "", "", ""],
    # 9: invalid monetary value -> rejected
    [
        "Torque wrench 10 Nm",
        "DM-TW-10",
        "Ardent Tools",
        "Tools",
        "pcs",
        ARDENT,
        "12..50",
        "USD",
        "",
        "",
        "",
    ],
    # 10: price without currency -> rejected (the organization default is never assumed)
    ["Drill bit 8 mm", "DM-DB-8", "Ardent Tools", "Tools", "pcs", ARDENT, "3.20", "", "", "", ""],
    # 11: ambiguous currency symbol -> rejected
    [
        "Bench vise 4 in",
        "DM-BV-4",
        "Ardent Tools",
        "Tools",
        "pcs",
        ARDENT,
        "$45.00",
        "",
        "",
        "",
        "",
    ],
    # 12: no code, no price -> imported but flagged for review
    ["Label roll 100x50", "", "", "", "", "", "", "", "", "", ""],
    # 13: explicitly labelled Toman -> stored as IRR (x10) with the original kept in the raw row
    [
        "Water filter cartridge",
        "DM-WF-10",
        "Sunrise",
        "Filtration",
        "pcs",
        SUNRISE,
        "1,500,000",
        "Toman",
        "",
        "",
        "2026-09-14",
    ],
]


def csv_bytes() -> bytes:
    lines = [",".join(_csv(c) for c in row) for row in [HEADERS, *ROWS]]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(HEADERS)
    for row in ROWS:
        cells: list[object] = list(row)
        if row[10]:
            cells[10] = date.fromisoformat(row[10])  # native spreadsheet date
        ws.append(cells)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csv(cell: str) -> str:
    return '"' + cell.replace('"', '""') + '"' if any(c in cell for c in ',"') else cell


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo_data")
    out.mkdir(parents=True, exist_ok=True)
    (out / "intl_demo_catalog.csv").write_bytes(csv_bytes())
    (out / "intl_demo_catalog.xlsx").write_bytes(xlsx_bytes())
    print(f"wrote {out}/intl_demo_catalog.csv and .xlsx")
