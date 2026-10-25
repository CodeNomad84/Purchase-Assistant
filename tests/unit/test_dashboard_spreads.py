import uuid
from decimal import Decimal as D

import pytest

from procurement.services.dashboard import QuotePoint, compute_price_spreads

P1, P2 = uuid.uuid4(), uuid.uuid4()
S1, S2, S3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def pt(product: uuid.UUID, sup: uuid.UUID, cur: str, price: str, day: int = 1) -> QuotePoint:
    return QuotePoint(product, "Item", sup, cur, D(price), day)


def test_spread_is_exact_decimal_math() -> None:
    [s] = compute_price_spreads([pt(P1, S1, "EUR", "0.29"), pt(P1, S2, "EUR", "0.35")])
    assert (s.lowest, s.highest, s.spread_percent) == (D("0.29"), D("0.35"), D("20.7"))


def test_currencies_are_never_mixed() -> None:
    assert compute_price_spreads([pt(P1, S1, "EUR", "1"), pt(P1, S2, "USD", "9")]) == []


def test_single_supplier_is_omitted_not_guessed() -> None:
    assert compute_price_spreads([pt(P1, S1, "EUR", "1")]) == []


def test_only_latest_quote_per_supplier_counts() -> None:
    points = [
        pt(P1, S1, "EUR", "10", day=1),
        pt(P1, S1, "EUR", "20", day=5),  # supersedes the older quote
        pt(P1, S2, "EUR", "10", day=3),
    ]
    [s] = compute_price_spreads(points)
    assert (s.lowest, s.highest, s.supplier_count) == (D("10"), D("20"), 2)


def test_zero_price_cannot_anchor_a_percentage() -> None:
    assert compute_price_spreads([pt(P1, S1, "EUR", "0"), pt(P1, S2, "EUR", "5")]) == []


def test_ranked_by_spread_and_limited() -> None:
    points = [
        pt(P1, S1, "EUR", "10"), pt(P1, S2, "EUR", "11"),
        pt(P2, S1, "EUR", "10"), pt(P2, S3, "EUR", "30"),
    ]  # fmt: skip
    result = compute_price_spreads(points, limit=1)
    assert [r.product_id for r in result] == [P2]


@pytest.mark.parametrize("n", [0])
def test_empty_input(n: int) -> None:
    assert compute_price_spreads([]) == []
