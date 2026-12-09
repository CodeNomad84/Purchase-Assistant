"""Requested line items read from a customer sheet: only what the file says, nothing invented."""

from decimal import Decimal

import pytest

from procurement.core.errors import AppError
from procurement.legacy.models import RawRecord
from procurement.services.sales.request_items import (
    MAX_ITEMS,
    extract_items,
    map_headers,
)


def record(row: int, table: str = "Sheet1", **fields: str) -> RawRecord:
    return RawRecord(
        idempotency_key=f"{table}:{row}",
        file_sha256="0" * 64,
        source_path="request.csv",
        table=table,
        row=row,
        ordinal=row,
        raw_fields=dict(fields),
    )


def test_headers_resolve_in_both_languages_and_ignore_unknown_columns() -> None:
    assert map_headers(["Name", "Qty", "Unit", "Colour"]) == {
        "name": "Name",
        "quantity": "Qty",
        "unit": "Unit",
    }
    assert map_headers(["نام کالا", "تعداد", "واحد"]) == {
        "name": "نام کالا",
        "quantity": "تعداد",
        "unit": "واحد",
    }
    # Arabic yeh is folded onto Persian yeh, so the same header typed differently still matches.
    assert map_headers(["نام كالا"])["name"] == "نام كالا"


def test_a_file_without_a_name_column_is_rejected_with_a_stated_reason() -> None:
    with pytest.raises(AppError) as excinfo:
        map_headers(["Price", "Supplier"])
    assert "product-name column" in str(excinfo.value)


def test_extract_keeps_values_and_reports_bad_rows_instead_of_guessing() -> None:
    records = [
        record(2, Name="Hex bolt M10", Qty="1200", Unit="PCS", Code="HB-10"),
        record(3, Name="   ", Qty="5"),
        record(4, Name="Nut M10", Qty="-3"),
        # "1,200" could be a thousand-and-two-hundred or twelve hundredths: refused, not guessed.
        record(5, Name="Bolt M12", Qty="1,200"),
        record(6, Name="Washer M10"),
    ]
    extraction = extract_items(records, map_headers(["Name", "Qty", "Unit", "Code"]))
    assert [i.name for i in extraction.items] == ["Hex bolt M10", "Washer M10"]
    assert [i.line_number for i in extraction.items] == [1, 2]
    first = extraction.items[0]
    assert first.quantity == Decimal("1200") and first.unit == "PCS"
    assert first.product_code == "HB-10"
    # A missing quantity stays missing: it is never defaulted to 1.
    assert extraction.items[1].quantity is None
    codes = [i.code for i in extraction.issues]
    assert codes == ["MISSING_NAME", "NON_POSITIVE_QUANTITY", "AMBIGUOUS_DECIMAL"]
    assert all(i.severity == "error" for i in extraction.issues)
    assert "row 3 (Sheet1)" in extraction.issues[0].message


def test_persian_digits_and_units_are_normalized_without_inventing_a_unit() -> None:
    records = [record(2, **{"نام کالا": "پیچ شش گوش", "تعداد": "۱۲", "واحد": "عدد"})]
    extraction = extract_items(records, map_headers(["نام کالا", "تعداد", "واحد"]))
    [item] = extraction.items
    assert item.quantity == Decimal("12")
    assert item.normalized_name == "پیچ شش گوش"
    assert item.unit == "عدد"


def test_an_empty_sheet_is_reported_rather_than_silently_accepted() -> None:
    extraction = extract_items([], map_headers(["Name"]))
    assert extraction.items == []
    assert [i.code for i in extraction.issues] == ["NO_ROWS"]


def test_line_reading_stops_at_the_limit_and_says_so() -> None:
    records = [record(i, Name=f"Item {i}") for i in range(2, MAX_ITEMS + 12)]
    extraction = extract_items(records, map_headers(["Name"]))
    assert len(extraction.items) == MAX_ITEMS
    assert "ITEM_LIMIT_REACHED" in [i.code for i in extraction.issues]
