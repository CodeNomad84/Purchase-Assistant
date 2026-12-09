"""Unit tests for committing reviewed rows: the money is recomputed, nothing is guessed.

The reviewed rows are the only import that never touches a parser, so they are also the only place
where a wrong total could be stored without a spreadsheet behind it. These tests pin the two rules
that prevent that: ``Decimal`` recomputation wins over a printed total, and an empty cell stays
empty (the normaliser, not this module, decides what is importable).
"""

from decimal import Decimal

import pytest

from procurement.schemas.imports import DetectionLineIn
from procurement.services.imports import mapping as mp
from procurement.services.imports.reviewed import (
    HEADERS,
    PARSER_NAME,
    REVIEWED_MAPPING,
    TABLE,
    parse_reviewed,
    reconcile_total,
    reviewed_cells,
)
from procurement.services.imports.rows import normalize_row

SHA = "d" * 64


def line(**overrides: object) -> DetectionLineIn:
    values: dict[str, object] = {
        "product_name": "Hex bolt M8x40",
        "quantity": "2",
        "unit_price": "10.00",
        "total_price": "20.00",
        "currency": "EUR",
        "supplier_name": "Acme GmbH",
    }
    return DetectionLineIn(**{**values, **overrides})


# ------------------------------------------------------------------ money is recomputed


def test_quantity_times_price_wins_over_the_printed_total() -> None:
    total = reconcile_total("2", "10.00", "25.00")
    assert total.amount == Decimal("20.0000")
    assert total.printed == Decimal("25.0000")
    assert total.note is not None and "20.0000" in total.note


def test_a_matching_printed_total_is_not_reported() -> None:
    total = reconcile_total("3", "1.5", "4.50")
    assert total.amount == Decimal("4.5000")
    assert total.note is None


def test_the_printed_total_is_kept_when_the_inputs_are_unreadable() -> None:
    total = reconcile_total("two", "10.00", "25.00")
    assert total.amount == Decimal("25.0000")
    assert total.note is None  # nothing was recomputed, so nothing disagrees


def test_missing_price_means_no_recomputed_total() -> None:
    total = reconcile_total("2", None, None)
    assert total.amount is None and total.printed is None and total.note is None


def test_four_decimal_money_is_multiplied_exactly() -> None:
    # 0.1 x 3 is exactly 0.3 - not the float 0.30000000000000004.
    assert reconcile_total("3", "0.1", None).amount == Decimal("0.3000")


# ------------------------------------------------------------------ the reviewed table


def test_each_reviewed_row_becomes_one_record() -> None:
    parsed = parse_reviewed(
        [line(), line(product_name="Washer", total_price="30.00")],
        file_sha256=SHA,
        source_path="scan.png",
    )
    assert parsed.parser_name == PARSER_NAME
    assert parsed.header_rows[TABLE] == 1
    assert [record.row for record in parsed.records] == [2, 3]
    assert parsed.records[0].raw_fields["product_name"] == "Hex bolt M8x40"
    assert parsed.records[0].raw_fields["unit"] is None
    assert parsed.records[0].raw_fields["total_price"] == "20.0000"
    assert len(parsed.records[0].raw_fields) == len(HEADERS)


def test_a_printed_total_that_disagrees_is_a_warning_not_a_silent_edit() -> None:
    parsed = parse_reviewed([line(total_price="25.00")], file_sha256=SHA, source_path="scan.png")
    issues = parsed.records[0].parse_issues
    assert [issue.code for issue in issues] == ["TOTAL_MISMATCH"]
    assert issues[0].severity == "warning"
    assert parsed.status.value == "parsed_with_errors"


def test_reviewed_cells_keep_the_document_text() -> None:
    values = reviewed_cells(line(quantity="2 dozen"), None)
    assert values["quantity"] == "2 dozen"  # never normalised here
    assert values["total_price"] == "20.00"  # the printed total, since nothing was recomputed


def test_blank_cells_are_absent_not_empty_strings() -> None:
    row = DetectionLineIn(product_name="  Bolt  ", technical_spec="   ", quantity="2")
    assert row.product_name == "Bolt"
    assert row.technical_spec is None
    assert row.unit_price is None


def test_numbers_from_json_are_stringified_without_interpretation() -> None:
    row = DetectionLineIn.model_validate(
        {"product_name": "Bolt", "quantity": 2, "unit_price": 1.234}
    )
    assert row.quantity == "2"
    assert row.unit_price == "1.234"


def test_an_unknown_reviewed_field_is_refused() -> None:
    with pytest.raises(ValueError):
        DetectionLineIn.model_validate({"product_name": "Bolt", "made_up": "x"})


# ------------------------------------------------------------------ what the normaliser decides


def test_a_reviewed_row_goes_through_the_same_normaliser() -> None:
    parsed = parse_reviewed([line()], file_sha256=SHA, source_path="scan.png")
    result = normalize_row(parsed.records[0], REVIEWED_MAPPING)
    assert result.status == "ok"
    assert result.normalized is not None
    assert result.normalized.name == "Hex bolt M8x40"
    assert result.normalized.unit_price == Decimal("10.00")
    assert result.normalized.quantity == Decimal("2")
    assert result.normalized.currency == "EUR"
    assert result.normalized.supplier_name == "Acme GmbH"


def test_a_reviewed_row_without_a_name_is_rejected_by_the_normaliser() -> None:
    parsed = parse_reviewed([line(product_name=None)], file_sha256=SHA, source_path="scan.png")
    result = normalize_row(parsed.records[0], REVIEWED_MAPPING)
    assert result.status == "rejected"
    assert [issue.code for issue in result.issues] == ["MISSING_REQUIRED_FIELD"]


def test_a_priced_reviewed_row_without_a_supplier_is_rejected() -> None:
    parsed = parse_reviewed([line(supplier_name=None)], file_sha256=SHA, source_path="scan.png")
    result = normalize_row(parsed.records[0], REVIEWED_MAPPING)
    assert result.status == "rejected"
    assert {issue.code for issue in result.issues} == {"SUPPLIER_MISSING"}


def test_the_reviewed_mapping_matches_the_canonical_field_table() -> None:
    assert set(REVIEWED_MAPPING.values()) <= set(HEADERS)
    assert set(REVIEWED_MAPPING) <= set(mp.FIELD_LABELS)
    assert "name" in REVIEWED_MAPPING
    assert "total_price" not in REVIEWED_MAPPING
