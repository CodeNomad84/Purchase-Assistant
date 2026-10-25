"""Synthetic Persian product/quotation sheet used by tests and as the manual-demo upload file.

All names, codes and prices are fictional. Regenerate the committed demo files with
``.venv/bin/python -m tests.fixtures.persian_demo demo_data``.
"""

import io
import sys
from datetime import date
from pathlib import Path

from openpyxl import Workbook

HEADERS = [
    "نام کالا",
    "کد کالا",
    "سازنده",
    "دسته‌بندی",
    "واحد",
    "تأمین‌کننده",
    "قیمت واحد",
    "ارز",
    "حداقل سفارش",
    "زمان تحویل (روز)",
    "تاریخ قیمت",
]

MOTOR = "الکتروموتور سه‌فاز ۱.۵ کیلووات"
VALVE = "شیر برقی ۱ اینچ"
CABLE = "کابل افشان ۳×۲.۵"

# (row, expected outcome) - the comments are what the preview must show.
ROWS: list[list[str]] = [
    # 1: new product + quote in Toman, Persian digits and thousands separators
    [
        MOTOR,
        "EM-15-3P",
        "شرکت نمونه موتور",
        "الکتریکال",
        "عدد",
        "تأمین‌کننده نمونه الف",
        "۱,۸۵۰,۰۰۰",
        "تومان",
        "۵",
        "۱۴",
        "2026-09-15",
    ],
    # 2: same product, other supplier, priced in Rial (a different currency; never converted)
    [
        MOTOR,
        "EM-15-3P",
        "شرکت نمونه موتور",
        "الکتریکال",
        "عدد",
        "تأمین‌کننده نمونه ب",
        "18,500,000",
        "ریال",
        "۱۰",
        "۲۱",
        "2026-09-16",
    ],
    # 3: currency embedded in the price text, currency column empty
    [
        VALVE,
        "SV-1-IN",
        "شرکت نمونه شیر",
        "اتصالات",
        "عدد",
        "تأمین‌کننده نمونه الف",
        "2,400,000 تومان",
        "",
        "",
        "",
        "2026-09-17",
    ],
    # 4: exact duplicate of row 1 -> duplicate row, skipped
    [
        MOTOR,
        "EM-15-3P",
        "شرکت نمونه موتور",
        "الکتریکال",
        "عدد",
        "تأمین‌کننده نمونه الف",
        "۱,۸۵۰,۰۰۰",
        "تومان",
        "۵",
        "۱۴",
        "2026-09-15",
    ],
    # 5: price without currency -> rejected (currency is never guessed)
    [
        "بلبرینگ ۶۲۰۵",
        "BR-6205",
        "شرکت نمونه یاتاقان",
        "مکانیکال",
        "عدد",
        "تأمین‌کننده نمونه الف",
        "1,950,000",
        "",
        "",
        "",
        "",
    ],
    # 6: missing product name -> rejected
    ["", "XX-000", "", "", "", "", "", "", "", "", ""],
    # 7: ambiguous separator (1,250 could be 1.25 or 1250) -> rejected, never guessed
    [
        "فیوز ۱۶ آمپر",
        "FU-16A",
        "شرکت نمونه برق",
        "الکتریکال",
        "عدد",
        "تأمین‌کننده نمونه ب",
        "125,000",
        "تومان",
        "",
        "",
        "",
    ],
    # 8: Jalali date -> rejected (not converted)
    [
        "کنتاکتور ۲۵ آمپر",
        "CT-25A",
        "شرکت نمونه برق",
        "الکتریکال",
        "عدد",
        "تأمین‌کننده نمونه ب",
        "3,100,000",
        "تومان",
        "",
        "",
        "۱۴۰۵/۰۶/۲۴",
    ],
    # 9: no code, no price -> created but flagged for review
    [CABLE, "", "", "", "", "", "", "", "", "", ""],
]


def csv_bytes() -> bytes:
    """UTF-8 with BOM, the encoding Excel produces for Persian CSV."""
    lines = [",".join(_csv(c) for c in row) for row in [HEADERS, *ROWS]]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")


def xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.sheet_view.rightToLeft = True
    ws.append(HEADERS)
    for row in ROWS:
        cells: list[object] = list(row)
        if row[10][:4].isdigit() and row[10][:2] == "20":
            cells[10] = date.fromisoformat(row[10])  # native spreadsheet date
        ws.append(cells)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csv(cell: str) -> str:
    return f'"{cell}"' if "," in cell or '"' in cell else cell


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo_data")
    out.mkdir(parents=True, exist_ok=True)
    (out / "fa_demo_catalog.csv").write_bytes(csv_bytes())
    (out / "fa_demo_catalog.xlsx").write_bytes(xlsx_bytes())
    print(f"wrote {out}/fa_demo_catalog.csv and .xlsx")
