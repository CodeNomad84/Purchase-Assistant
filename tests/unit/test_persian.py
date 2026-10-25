from decimal import Decimal

import pytest

from procurement.core.text import normalize_name
from procurement.legacy.columns import normalize_header
from procurement.legacy.normalize import (
    NormalizationError,
    parse_currency,
    parse_date,
    parse_decimal,
    parse_price,
)
from procurement.services.imports.mapping import auto_map
from tests.fixtures.persian_demo import HEADERS


def test_persian_and_arabic_indic_digits_parse_losslessly() -> None:
    assert parse_decimal("۱۲٫۵۰") == Decimal("12.50")
    assert parse_decimal("١٢٫٥") == Decimal("12.5")
    assert parse_decimal("۱,۸۵۰,۰۰۰") == Decimal("1850000")
    assert parse_decimal("۱٬۸۵۰٬۰۰۰") == Decimal("1850000")


def test_persian_digits_do_not_bypass_the_ambiguity_rule() -> None:
    with pytest.raises(NormalizationError) as err:
        parse_decimal("۱۲۵,۰۰۰")
    assert err.value.code == "AMBIGUOUS_DECIMAL"


@pytest.mark.parametrize(
    ("raw", "label"),
    [("ریال", "IRR"), ("IRR", "IRR"), ("تومان", "IRT"), ("toman", "IRT"), ("IRT", "IRT")],
)
def test_toman_is_only_a_label_and_rial_is_irr(raw: str, label: str) -> None:
    assert parse_currency(raw, allow_toman=True) == label


def test_toman_is_rejected_where_denominations_are_not_handled() -> None:
    for raw in ("toman", "تومان", "IRT"):
        with pytest.raises(NormalizationError) as err:
            parse_currency(raw)
        assert err.value.code == "UNSUPPORTED_DENOMINATION"


@pytest.mark.parametrize("raw", ["Rial", "rials", "Riyal"])
def test_english_rial_is_ambiguous_between_countries(raw: str) -> None:
    with pytest.raises(NormalizationError) as err:
        parse_currency(raw, allow_toman=True)
    assert err.value.code == "AMBIGUOUS_CURRENCY"


def test_arabic_yeh_variant_of_rial_is_recognised() -> None:
    assert parse_currency("ريال") == "IRR"


def test_unknown_currency_word_is_still_rejected() -> None:
    with pytest.raises(NormalizationError) as err:
        parse_currency("دینار")
    assert err.value.code == "INVALID_CURRENCY"


@pytest.mark.parametrize(
    ("raw", "amount", "currency"),
    [
        ("2,400,000 تومان", "2400000", "IRT"),
        ("۱۸,۵۰۰,۰۰۰ ریال", "18500000", "IRR"),
        ("Toman 2,400,000", "2400000", "IRT"),
        ("2,400,000", "2400000", None),
    ],
)
def test_currency_embedded_in_price_text(raw: str, amount: str, currency: str | None) -> None:
    assert parse_price(raw, allow_toman=True) == (Decimal(amount), currency)


def test_jalali_dates_are_rejected_not_misread_as_gregorian() -> None:
    for raw in ("۱۴۰۵/۰۶/۲۴", "1405-06-24", "1403/5/12"):
        with pytest.raises(NormalizationError) as err:
            parse_date(raw)
        assert err.value.code == "UNSUPPORTED_CALENDAR"
    assert parse_date("۲۰۲۶-۰۹-۱۵").isoformat() == "2026-09-15"


def test_every_persian_demo_header_maps_to_a_distinct_field() -> None:
    fields, ambiguous = auto_map(HEADERS)
    assert ambiguous == {}
    assert len(fields) == len(HEADERS) == 11
    assert fields["name"] == "نام کالا" and fields["lead_time_days"] == "زمان تحویل (روز)"


def test_header_and_name_keys_unify_arabic_and_persian_letter_variants() -> None:
    assert normalize_header("تأمین‌کننده") == normalize_header("تأمین کننده")
    assert normalize_header("قيمت واحد") == normalize_header("قیمت واحد")
    assert normalize_name("شیر برقی ۱ اینچ") == normalize_name("شير برقي 1 اينچ")
