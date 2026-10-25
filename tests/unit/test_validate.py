from datetime import date
from decimal import Decimal

from procurement.legacy.models import Issue, RawRecord, idempotency_key
from procurement.legacy.normalize import DateOrder, DecimalLocale
from procurement.legacy.validate import ValidationOptions, validate_records

SHA = "a" * 64
HEADERS = [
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


def rec(
    row: int,
    values: list[str | None],
    headers: list[str] = HEADERS,
    sha: str = SHA,
    cell_types: dict[str, str] | None = None,
) -> RawRecord:
    return RawRecord(
        idempotency_key=idempotency_key(sha, "csv", row),
        file_sha256=sha,
        source_path="f.csv",
        table="csv",
        row=row,
        ordinal=row - 1,
        raw_fields=dict(zip(headers, values, strict=False)),
        cell_types=cell_types or {},
    )


def codes(result) -> set[str]:  # type: ignore[no-untyped-def]
    return {i.code for i in result.issues if i.severity == "error"}


def test_valid_record_is_normalized_and_keeps_raw() -> None:
    [r] = validate_records(
        [
            rec(
                2,
                [
                    "RFQ-1",
                    "1",
                    " Hex  bolt ",
                    "1200",
                    "pcs",
                    "0.12",
                    "eur",
                    "2026-03-01",
                    "Acme  GmbH",
                ],
            )
        ]
    )
    assert r.status == "valid"
    n = r.normalized
    assert n is not None
    assert (n.inquiry_reference, n.line_number, n.description) == ("RFQ-1", 1, "Hex bolt")
    assert (n.quantity, n.unit, n.target_unit_price, n.currency) == (
        Decimal("1200"),
        "PCS",
        Decimal("0.12"),
        "EUR",
    )
    assert n.needed_by == date(2026, 3, 1)
    assert n.supplier_name == "Acme GmbH"
    assert r.record.raw_fields["Description"] == " Hex  bolt "  # raw preserved verbatim


def test_missing_critical_fields_quarantine_instead_of_guessing() -> None:
    results = validate_records(
        [
            rec(2, ["RFQ-1", "1", "Bolt", "", "pcs", "", "", "", ""]),
            rec(3, ["", "1", "Bolt", "5", "pcs", "", "", "", ""]),
            rec(4, ["RFQ-1", "2", "  ", "5", "pcs", "", "", "", ""]),
        ]
    )
    assert [r.status for r in results] == ["quarantined"] * 3
    assert all("MISSING_REQUIRED_FIELD" in codes(r) for r in results)
    assert [r.issues[0].field for r in results] == ["quantity", "inquiry_ref", "description"]
    assert all(r.normalized is None for r in results)


def test_price_without_currency_is_quarantined_never_inferred() -> None:
    [r] = validate_records([rec(2, ["RFQ-1", "1", "Bolt", "5", "pcs", "2.10", "", "", ""])])
    assert r.status == "quarantined"
    assert codes(r) == {"CURRENCY_MISSING"}


def test_currency_conflict_between_price_text_and_column() -> None:
    [r] = validate_records([rec(2, ["RFQ-1", "1", "Bolt", "5", "pcs", "USD 2.10", "EUR", "", ""])])
    assert codes(r) == {"CURRENCY_CONFLICT"}


def test_ambiguous_date_and_decimal_are_quarantined_unless_locale_given() -> None:
    row = rec(2, ["RFQ-1", "1", "Bolt", "1.234", "pcs", "", "", "03/04/2026", ""])
    [r] = validate_records([row])
    assert codes(r) == {"AMBIGUOUS_DECIMAL", "AMBIGUOUS_DATE"}
    [fixed] = validate_records(
        [row], ValidationOptions(decimal_locale=DecimalLocale.EU, date_order=DateOrder.DMY)
    )
    assert fixed.status == "valid"
    assert fixed.normalized is not None
    assert fixed.normalized.quantity == Decimal("1234")
    assert fixed.normalized.needed_by == date(2026, 4, 3)


def test_line_numbers_derived_from_source_order_and_flagged() -> None:
    results = validate_records(
        [
            rec(2, ["RFQ-1", "", "A", "1", "", "", "", "", ""]),
            rec(3, ["RFQ-2", "", "B", "1", "", "", "", "", ""]),
            rec(4, ["RFQ-1", "", "C", "1", "", "", "", "", ""]),
        ]
    )
    lines = [
        (r.normalized.inquiry_reference, r.normalized.line_number, r.normalized.line_number_derived)
        for r in results
        if r.normalized
    ]
    assert lines == [("RFQ-1", 1, True), ("RFQ-2", 1, True), ("RFQ-1", 2, True)]


def test_duplicate_line_numbers_quarantine_every_claimant() -> None:
    results = validate_records(
        [
            rec(2, ["RFQ-1", "1", "A", "1", "", "", "", "", ""]),
            rec(3, ["RFQ-1", "1", "B", "2", "", "", "", "", ""]),
            rec(4, ["RFQ-1", "2", "C", "3", "", "", "", "", ""]),
        ]
    )
    assert [r.status for r in results] == ["quarantined", "quarantined", "valid"]
    assert codes(results[0]) == {"DUPLICATE_LINE_NUMBER"}


def test_ambiguous_columns_are_not_resolved_by_picking_one() -> None:
    headers = ["Inquiry Ref", "Description", "Qty", "Quantity"]
    [r] = validate_records([rec(2, ["RFQ-1", "Bolt", "5", "7"], headers)])
    assert r.status == "quarantined"
    assert "AMBIGUOUS_COLUMN" in codes(r)


def test_missing_column_entirely_quarantines() -> None:
    [r] = validate_records([rec(2, ["RFQ-1", "Bolt"], ["Inquiry Ref", "Description"])])
    assert r.status == "quarantined"
    assert [i.field for i in r.issues] == ["quantity"]


def test_parse_issues_carry_through_to_quarantine() -> None:
    bad = rec(2, ["RFQ-1", "1", "Bolt", "5", "", "", "", "", ""]).model_copy(
        update={"parse_issues": [Issue(code="ROW_WIDTH_MISMATCH", message="x")]}
    )
    [r] = validate_records([bad])
    assert r.status == "quarantined"
    assert codes(r) == {"ROW_WIDTH_MISMATCH"}


def test_native_excel_date_cell_type_is_unambiguous() -> None:
    [r] = validate_records(
        [
            rec(
                2,
                ["RFQ-1", "1", "Bolt", "5", "", "", "", "2026-04-03T00:00:00", ""],
                cell_types={"Needed By": "datetime"},
            )
        ]
    )
    assert r.status == "valid"
    assert r.normalized is not None
    assert r.normalized.needed_by == date(2026, 4, 3)


def test_overlong_values_are_flagged() -> None:
    [r] = validate_records([rec(2, ["R" * 101, "1", "Bolt", "5", "u" * 40, "", "", "", ""])])
    assert [i.field for i in r.issues if i.code == "VALUE_TOO_LONG"] == ["inquiry_ref", "unit"]
