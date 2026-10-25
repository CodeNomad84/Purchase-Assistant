from datetime import date
from decimal import Decimal

import pytest

from procurement.legacy.normalize import (
    DateOrder,
    DecimalLocale,
    NormalizationError,
    normalize_unit,
    parse_currency,
    parse_date,
    parse_decimal,
    parse_line_number,
    parse_price,
    parse_quantity,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12", "12"),
        ("0.5", "0.5"),
        ("1,234.56", "1234.56"),
        ("1.234,56", "1234.56"),
        ("1 234,5", "1234.5"),
        ("1'234.50", "1234.50"),
        ("1.234.567", "1234567"),
        ("1,5", "1.5"),
        ("(12.50)", "-12.50"),
        ("-3", "-3"),
        ("0,123", "0.123"),
    ],
)
def test_parse_decimal_unambiguous(raw: str, expected: str) -> None:
    value = parse_decimal(raw)
    assert value == Decimal(expected)
    assert isinstance(value, Decimal)


@pytest.mark.parametrize("raw", ["1.234", "1,234", "123,456"])
def test_parse_decimal_ambiguous_is_rejected_not_guessed(raw: str) -> None:
    with pytest.raises(NormalizationError) as err:
        parse_decimal(raw)
    assert err.value.code == "AMBIGUOUS_DECIMAL"


def test_explicit_locale_resolves_ambiguity() -> None:
    assert parse_decimal("1.234", locale=DecimalLocale.US) == Decimal("1.234")
    assert parse_decimal("1.234", locale=DecimalLocale.EU) == Decimal("1234")
    assert parse_decimal("1,234", locale=DecimalLocale.US) == Decimal("1234")
    assert parse_decimal("1,234", locale=DecimalLocale.EU) == Decimal("1.234")


@pytest.mark.parametrize(
    "raw", ["abc", "1,23,4", "1e5", "NaN", "Infinity", ".", "1..2", "12abc", ""]
)
def test_parse_decimal_rejects_garbage(raw: str) -> None:
    with pytest.raises(NormalizationError):
        parse_decimal(raw)


def test_quantity_rules() -> None:
    assert parse_quantity("10") == Decimal("10")
    assert parse_quantity("2.5") == Decimal("2.5")
    for bad, code in [
        ("0", "NON_POSITIVE_QUANTITY"),
        ("-1", "NON_POSITIVE_QUANTITY"),
        ("1.1234567", "PRECISION_EXCEEDED"),
        ("1" * 13, "VALUE_OUT_OF_RANGE"),
    ]:
        with pytest.raises(NormalizationError) as err:
            parse_quantity(bad)
        assert err.value.code == code


def test_price_never_rounds_silently() -> None:
    assert parse_price("0.1234") == (Decimal("0.1234"), None)
    with pytest.raises(NormalizationError) as err:
        parse_price("0.30000000000000004")
    assert err.value.code == "PRECISION_EXCEEDED"


def test_price_negative_rejected() -> None:
    with pytest.raises(NormalizationError) as err:
        parse_price("-1.00")
    assert err.value.code == "NEGATIVE_AMOUNT"


@pytest.mark.parametrize(
    ("raw", "amount", "currency"),
    [
        ("EUR 1.234,50", "1234.50", "EUR"),
        ("12.50 usd", "12.50", "USD"),
        ("€ 3", "3", "EUR"),
        ("£2,50", "2.50", "GBP"),
        ("7", "7", None),
    ],
)
def test_price_with_embedded_currency(raw: str, amount: str, currency: str | None) -> None:
    assert parse_price(raw) == (Decimal(amount), currency)


@pytest.mark.parametrize("raw", ["$ 5", "¥100", "5 kr"])
def test_ambiguous_currency_symbols_rejected(raw: str) -> None:
    with pytest.raises(NormalizationError) as err:
        parse_price(raw)
    assert err.value.code == "AMBIGUOUS_CURRENCY"


def test_currency_codes() -> None:
    assert parse_currency(" eur ") == "EUR"
    assert parse_currency("€") == "EUR"
    for bad, code in [
        ("EURO", "INVALID_CURRENCY"),
        ("XXX", "INVALID_CURRENCY"),
        ("$", "AMBIGUOUS_CURRENCY"),
    ]:
        with pytest.raises(NormalizationError) as err:
            parse_currency(bad)
        assert err.value.code == code


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-03-01", date(2026, 3, 1)),
        ("2026/3/1", date(2026, 3, 1)),
        ("15/03/2026", date(2026, 3, 15)),  # day > 12: only day-first is possible
        ("03/15/2026", date(2026, 3, 15)),  # second > 12: only month-first is possible
        ("05/05/2026", date(2026, 5, 5)),  # same either way
    ],
)
def test_parse_date_unambiguous(raw: str, expected: date) -> None:
    assert parse_date(raw) == expected


def test_ambiguous_date_rejected_unless_order_given() -> None:
    with pytest.raises(NormalizationError) as err:
        parse_date("03/04/2026")
    assert err.value.code == "AMBIGUOUS_DATE"
    assert parse_date("03/04/2026", order=DateOrder.DMY) == date(2026, 4, 3)
    assert parse_date("03/04/2026", order=DateOrder.MDY) == date(2026, 3, 4)


@pytest.mark.parametrize("raw", ["2026-02-30", "32/01/2026", "1/1/26", "tomorrow", "2026-13-01"])
def test_invalid_dates_rejected(raw: str) -> None:
    with pytest.raises(NormalizationError):
        parse_date(raw)


def test_native_spreadsheet_date() -> None:
    assert parse_date("2026-03-01T00:00:00", cell_type="datetime") == date(2026, 3, 1)


def test_line_number_and_units() -> None:
    assert parse_line_number("3") == 3
    assert parse_line_number("3.0") == 3
    for bad in ["0", "-1", "1.5", "abc", ""]:
        with pytest.raises(NormalizationError):
            parse_line_number(bad)
    assert normalize_unit(" Pcs. ") == "PCS"
    assert normalize_unit("Kilograms") == "KG"
    assert normalize_unit("  drum   200l ") == "drum 200l"  # unknown: cleaned, never guessed
    assert normalize_unit("Each") == "Each"  # not a confirmed equivalence: kept as written
    assert normalize_unit("box") == "box"


def test_unit_aliases_are_configurable(tmp_path):  # type: ignore[no-untyped-def]
    from procurement.legacy.normalize import load_unit_aliases

    path = tmp_path / "units.json"
    path.write_text('{"Each": "pcs", "Box": "BOX"}')
    aliases = load_unit_aliases(path)
    assert normalize_unit("each", aliases) == "PCS" and normalize_unit("BOX", aliases) == "BOX"
    assert normalize_unit("kilogram", aliases) == "KG"  # defaults retained
    path.write_text("[1]")
    with pytest.raises(ValueError):
        load_unit_aliases(path)
