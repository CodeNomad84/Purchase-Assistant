"""Pure quotation rules: deterministic Decimal totals, validation, content fingerprint."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from procurement.schemas.quotation import QuotationContent, QuotationCreate
from procurement.services.quotation.domain import (
    InquiryLineRef,
    QuotationRuleError,
    build_revision,
    line_total,
    missing_lines,
)

TODAY = date(2026, 10, 26)
LINES = [
    InquiryLineRef(1, Decimal("100"), "pcs"),
    InquiryLineRef(2, Decimal("50"), "m"),
]


def content(**kw: object) -> QuotationContent:
    base: dict[str, object] = {"currency": "EUR"}
    base.update(kw)
    return QuotationContent.model_validate(base)


def line(n: int, qty: str, price: str, unit: str | None = "pcs") -> dict[str, object]:
    return {"line_number": n, "quantity": qty, "unit": unit, "unit_price": price}


def build(c: QuotationContent, **kw: object) -> object:
    return build_revision(c, LINES, today=TODAY, source={"kind": "manual"}, **kw)  # type: ignore[arg-type]


def test_total_is_exact_sum_of_rounded_line_totals_without_binary_floats() -> None:
    draft = build_revision(
        content(lines=[line(1, "3", "0.1"), line(2, "3", "0.2", "m")]),
        LINES,
        today=TODAY,
        source={"kind": "manual"},
    )
    assert draft.total_amount == Decimal("0.9000")  # 0.1+0.2 style sums are exact
    assert draft.payload["lines"][0]["line_total"] == "0.3000"


@pytest.mark.parametrize(
    ("qty", "price", "expected"),
    [
        ("0.5", "0.0001", "0.0000"),  # 0.00005 -> half-even to the even neighbour
        ("1.5", "0.0001", "0.0002"),  # 0.00015 -> 0.0002
        ("0.333333", "10", "3.3333"),  # 3.33333
        ("1000000", "999999.9999", "999999999900.0000"),
    ],
)
def test_line_total_rounds_half_even(qty: str, price: str, expected: str) -> None:
    assert line_total(Decimal(qty), Decimal(price)) == Decimal(expected)


def test_supplied_total_must_match_lines_and_is_never_corrected() -> None:
    with pytest.raises(QuotationRuleError) as exc:
        build(content(lines=[line(1, "2", "10")], total_amount="21"))
    assert exc.value.code == "TOTAL_MISMATCH"
    ok = build(content(lines=[line(1, "2", "10")], total_amount="20"))
    assert ok.total_amount == Decimal("20.0000")  # type: ignore[attr-defined]


def test_total_only_quotation_keeps_explicit_total_and_has_no_lines() -> None:
    draft = build(content(total_amount="1234.5"))
    assert draft.total_amount == Decimal("1234.5")  # type: ignore[attr-defined]
    assert "lines" not in draft.payload  # type: ignore[attr-defined]


def test_unknown_inquiry_line_is_rejected() -> None:
    with pytest.raises(QuotationRuleError) as exc:
        build(content(lines=[line(9, "1", "1")]))
    assert exc.value.code == "UNKNOWN_LINE"


def test_future_quote_date_is_rejected_but_today_is_fine() -> None:
    build(content(total_amount="1", quoted_on=TODAY))
    with pytest.raises(QuotationRuleError) as exc:
        build(content(total_amount="1", quoted_on=TODAY + timedelta(days=5)))
    assert exc.value.code == "QUOTE_DATE_IN_FUTURE"


def test_expired_validity_is_recorded_not_rejected() -> None:
    draft = build(content(total_amount="1", valid_until=TODAY - timedelta(days=30)))
    assert draft.valid_until == TODAY - timedelta(days=30)  # type: ignore[attr-defined]


def test_fingerprint_covers_commercial_content_only() -> None:
    a = build(content(total_amount="5", payment_terms="Net 30"))
    b = build_revision(
        content(total_amount="5", payment_terms="Net 30"),
        LINES,
        today=TODAY,
        source={"kind": "import", "import_job_id": "x"},
        revision_reason="re-sent",
    )
    c = build(content(total_amount="5", payment_terms="Net 45"))
    assert a.fingerprint() == b.fingerprint()  # type: ignore[attr-defined]
    assert a.fingerprint() != c.fingerprint()  # type: ignore[attr-defined]


def test_missing_lines_reports_unquoted_rfq_lines() -> None:
    assert missing_lines([1], LINES) == [2]
    assert missing_lines([1, 2], LINES) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"currency": "eur", "total_amount": "1"},
        {"currency": "EURO", "total_amount": "1"},
        {"currency": "EUR"},  # neither lines nor total
        {"currency": "EUR", "total_amount": "-1"},
        {"currency": "EUR", "total_amount": "1.00001"},  # more than 4 decimals: never rounded
        {"currency": "EUR", "total_amount": "NaN"},
        {"currency": "EUR", "total_amount": "Infinity"},
        {"currency": "EUR", "total_amount": "1", "lead_time_days": -1},
        {"currency": "EUR", "total_amount": "1", "lead_time_days": 99999},
        {
            "currency": "EUR",
            "total_amount": "1",
            "quoted_on": "2026-02-01",
            "valid_until": "2026-01-01",
        },
        {"currency": "EUR", "lines": [line(1, "0", "1")]},
        {"currency": "EUR", "lines": [line(1, "1", "-1")]},
        {"currency": "EUR", "lines": [line(1, "1", "1"), line(1, "2", "1")]},
        {"currency": "EUR", "total_amount": "1", "organization_id": "x"},
        {"currency": "EUR", "total_amount": "1", "payment_terms": "   "},
    ],
)
def test_invalid_content_is_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        QuotationContent.model_validate(bad)


def test_create_requires_reference_and_rejects_client_organization() -> None:
    body = {
        "inquiry_id": "3f1f2c7e-0000-4000-8000-000000000001",
        "supplier_id": "3f1f2c7e-0000-4000-8000-000000000002",
        "currency": "EUR",
        "total_amount": "1",
    }
    with pytest.raises(ValidationError):
        QuotationCreate.model_validate(body)
    with pytest.raises(ValidationError):
        QuotationCreate.model_validate({**body, "quotation_reference": " ", "x": 1})
    ok = QuotationCreate.model_validate({**body, "quotation_reference": "  Q-1 "})
    assert ok.quotation_reference == "Q-1"
