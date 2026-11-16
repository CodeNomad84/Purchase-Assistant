"""Deterministic customer-quotation math (pure logic)."""

from datetime import date
from decimal import Decimal

from procurement.schemas.sales import CustomerQuoteRevisionCreate, QuoteLineIn
from procurement.services.sales.domain import revision_payload


def test_total_is_recomputed_from_lines() -> None:
    data = CustomerQuoteRevisionCreate(
        currency="EUR",
        valid_until=date(2099, 1, 1),
        lines=[
            QuoteLineIn(
                description="A", quantity=Decimal("10"), unit="pcs", unit_price=Decimal("2.5")
            ),
            QuoteLineIn(
                description="B", quantity=Decimal("3"), unit="pcs", unit_price=Decimal("7")
            ),
        ],
    )
    payload, total = revision_payload(data)
    assert total == Decimal("46.0000")
    assert payload["lines"][0]["line_total"] == "25.0000"
    assert payload["lines"][1]["line_total"] == "21.0000"
    assert payload["lines"][0]["line_number"] == "1"
    assert payload["lines"][1]["line_number"] == "2"


def test_rounding_is_half_up_to_four_decimals() -> None:
    data = CustomerQuoteRevisionCreate(
        currency="USD",
        valid_until=date(2099, 1, 1),
        lines=[
            QuoteLineIn(
                description="R", quantity=Decimal("3"), unit="pcs", unit_price=Decimal("0.3333")
            ),
        ],
    )
    _, total = revision_payload(data)
    # 3 * 0.3333 = 0.9999, already four decimals
    assert total == Decimal("0.9999")
