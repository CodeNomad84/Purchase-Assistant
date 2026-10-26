"""Pure comparison logic: scoring, currency separation, incompleteness, flags."""

import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from pydantic import ValidationError

from procurement.models.enums import SupplierStatus
from procurement.schemas.comparison import Criteria, Flag
from procurement.services.comparison.engine import (
    InquiryLineInput,
    QuoteInput,
    evaluate,
    line_prices,
)

TODAY = date(2026, 6, 1)
LINES = [InquiryLineInput(1, "Bolt", D("100"), "pcs"), InquiryLineInput(2, "Nut", D("50"), "pcs")]


def q(
    name: str,
    total: str,
    *,
    currency: str = "EUR",
    lead: int | None = 10,
    status: SupplierStatus = SupplierStatus.APPROVED,
    valid_until: date | None = None,
    payload: dict[str, Any] | None = None,
) -> QuoteInput:
    return QuoteInput(
        quote_id=uuid.uuid5(uuid.NAMESPACE_DNS, name),
        quote_revision_id=uuid.uuid5(uuid.NAMESPACE_DNS, name + "-rev"),
        revision_number=1,
        has_newer_revision=False,
        supplier_id=uuid.uuid5(uuid.NAMESPACE_DNS, name + "-sup"),
        supplier_name=name,
        supplier_status=status,
        currency=currency,
        total_amount=D(total),
        lead_time_days=lead,
        valid_until=valid_until,
        payload=payload or {},
    )


def ev(quotes: list[QuoteInput], price: str = "100", lead: str = "0"):  # type: ignore[no-untyped-def]
    return evaluate(quotes, Criteria(price_weight=D(price), lead_time_weight=D(lead)), LINES, TODAY)


def by_name(result, name: str):  # type: ignore[no-untyped-def]
    return next(e for g in result.groups for e in g.entries if e.supplier_name == name)


def test_price_only_ranks_lowest_total_first_with_exact_decimals() -> None:
    r = ev([q("B", "1200.10"), q("A", "1000.05"), q("C", "1500.00")])
    (group,) = r.groups
    assert [(e.supplier_name, e.rank) for e in group.entries] == [("A", 1), ("B", 2), ("C", 3)]
    assert by_name(r, "A").weighted_score == D("100")
    assert by_name(r, "C").weighted_score == D("0")
    # (1500 - 1200.10) / (1500 - 1000.05) * 100 = 59.98599... -> 59.9860 (exact decimal arithmetic)
    assert by_name(r, "B").weighted_score == D("59.9860")


def test_currencies_are_never_mixed_or_converted() -> None:
    r = ev(
        [
            q("EurCheap", "100", currency="EUR"),
            q("UsdCheaper", "90", currency="USD"),
            q("EurDear", "200", currency="EUR"),
        ]
    )
    assert r.cross_currency is True
    assert [g.currency for g in r.groups] == ["EUR", "USD"]
    eur, usd = r.groups
    assert [e.supplier_name for e in eur.entries] == ["EurCheap", "EurDear"]
    # the USD quote ranks first IN ITS OWN GROUP; the lower number does not beat EUR quotes
    assert [(e.supplier_name, e.rank) for e in usd.entries] == [("UsdCheaper", 1)]
    assert Flag.SINGLE_QUOTE_IN_CURRENCY in usd.entries[0].flags
    assert by_name(r, "EurCheap").rank == 1 and by_name(r, "EurDear").rank == 2


def test_weighted_scoring_uses_configured_weights_exactly() -> None:
    quotes = [q("Cheap-Slow", "100", lead=30), q("Dear-Fast", "200", lead=10)]
    r = ev(quotes, price="70", lead="30")
    assert by_name(r, "Cheap-Slow").weighted_score == D("70")  # 70*100 + 30*0
    assert by_name(r, "Dear-Fast").weighted_score == D("30")  # 70*0 + 30*100
    assert by_name(r, "Cheap-Slow").rank == 1
    r = ev(quotes, price="20", lead="80")
    assert by_name(r, "Dear-Fast").rank == 1  # weights change the outcome, deterministically


def test_missing_lead_time_makes_the_quotation_incomplete_without_redistributing_weights() -> None:
    r = ev(
        [q("A", "100", lead=10), q("B", "200", lead=20), q("NoLead", "50", lead=None)],
        price="50",
        lead="50",
    )
    nolead = by_name(r, "NoLead")
    assert nolead.complete is False
    assert nolead.weighted_score is None and nolead.rank is None and nolead.price_score is None
    assert nolead.recommendable is False
    assert Flag.MISSING_LEAD_TIME in nolead.flags
    assert r.incomplete_count == 1
    # the others are scored with the original 50/50 weights, not rescaled to cover the gap
    assert by_name(r, "A").weighted_score == D("100")
    assert by_name(r, "B").weighted_score == D("0")
    (group,) = r.groups
    assert group.ranked_count == 2 and group.entries[-1].supplier_name == "NoLead"


def test_missing_lead_time_is_only_informational_when_lead_time_has_no_weight() -> None:
    r = ev([q("A", "100", lead=None), q("B", "200", lead=5)])
    a = by_name(r, "A")
    assert a.complete and a.rank == 1 and a.recommendable
    assert Flag.LEAD_TIME_NOT_PROVIDED in a.flags and Flag.MISSING_LEAD_TIME not in a.flags
    assert a.source.lead_time_days is None  # never filled in


def test_equal_offers_score_100_and_ties_share_a_rank() -> None:
    r = ev([q("A", "100"), q("B", "100"), q("C", "150")])
    assert by_name(r, "A").weighted_score == D("100")
    assert by_name(r, "A").rank == 1 and by_name(r, "B").rank == 1 and by_name(r, "C").rank == 3
    r = ev([q("X", "100"), q("Y", "100")])
    assert by_name(r, "X").rank == by_name(r, "Y").rank == 1


def test_expired_blocked_and_unapproved_suppliers_are_flagged_and_not_blindly_recommendable() -> (
    None
):
    r = ev(
        [
            q("Old", "100", valid_until=TODAY - timedelta(days=1)),
            q("Today", "110", valid_until=TODAY),
            q("Bad", "120", status=SupplierStatus.BLOCKED),
            q("New", "130", status=SupplierStatus.CANDIDATE),
            q("Ok", "140"),
        ]
    )
    assert Flag.QUOTE_EXPIRED in by_name(r, "Old").flags and not by_name(r, "Old").recommendable
    assert Flag.QUOTE_EXPIRED not in by_name(r, "Today").flags  # valid through the stated date
    assert Flag.SUPPLIER_BLOCKED in by_name(r, "Bad").flags and not by_name(r, "Bad").recommendable
    new = by_name(r, "New")
    assert Flag.SUPPLIER_NOT_APPROVED in new.flags and new.recommendable  # warning, not a ban
    assert by_name(r, "Ok").flags.count(Flag.SUPPLIER_NOT_APPROVED) == 0


def test_payment_terms_are_shown_verbatim_or_flagged_missing_never_invented() -> None:
    r = ev(
        [
            q("A", "1", payload={"payment_terms": "  Net 30  "}),
            q("B", "2"),
            q("C", "3", payload={"payment_terms": 30}),
            q("D", "4", payload={"payment_terms": "x" * 501}),
        ]
    )
    assert by_name(r, "A").source.payment_terms == "Net 30"
    for name in ("B", "C", "D"):
        assert by_name(r, name).source.payment_terms is None
        assert Flag.PAYMENT_TERMS_NOT_PROVIDED in by_name(r, name).flags


def test_newer_revision_is_flagged() -> None:
    base = q("A", "1")
    stale = QuoteInput(**{**base.__dict__, "has_newer_revision": True})
    assert Flag.SUPERSEDED_REVISION in by_name(ev([stale]), "A").flags


def test_ordering_is_deterministic_regardless_of_input_order() -> None:
    quotes = [q("A", "100"), q("B", "100"), q("C", "100"), q("D", "90")]
    first = ev(quotes)
    second = ev(list(reversed(quotes)))
    assert first == second


def test_empty_input_has_no_groups() -> None:
    r = ev([])
    assert r.groups == [] and r.cross_currency is False and r.incomplete_count == 0


@pytest.mark.parametrize(
    ("price", "lead"), [("60", "30"), ("100", "10"), ("-5", "105"), ("110", "-10")]
)
def test_weights_must_be_valid_and_add_up_to_exactly_100(price: str, lead: str) -> None:
    with pytest.raises(ValidationError):
        Criteria(price_weight=D(price), lead_time_weight=D(lead))


def test_line_prices_only_when_the_payload_validates_against_the_inquiry() -> None:
    ok = line_prices({"lines": [{"line_number": 1, "unit_price": "1.25"}]}, LINES)
    assert ok is not None and [(x.line_number, x.unit_price) for x in ok] == [
        (1, D("1.25")),
        (2, None),  # an unpriced line stays unpriced
    ]
    for bad in (
        {"lines": [{"line_number": 9, "unit_price": "1"}]},  # unknown line
        {"lines": [{"line_number": 1, "unit_price": "1"}, {"line_number": 1, "unit_price": "2"}]},
        {"lines": [{"line_number": 1, "unit_price": "-1"}]},
        {"lines": [{"line_number": 1, "unit_price": "1", "extra": 1}]},
        {"lines": "nope"},
        {"lines": [{"line_number": 1}]},
        {},
    ):
        assert line_prices(bad, LINES) is None, bad
