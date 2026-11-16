"""Validation of the customer-quotation input schema (pure, no database).

A quotation must carry a validity date and it must be usable: the API rejects a revision that is
already expired or that expires before it was issued, so no "ready" quote can be born stale.
"""

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from procurement.core.clock import utcnow
from procurement.schemas.sales import CustomerQuoteRevisionCreate

TODAY = utcnow().date()


def _revision(**overrides: object) -> CustomerQuoteRevisionCreate:
    payload: dict[str, object] = {
        "currency": "EUR",
        "valid_until": TODAY + timedelta(days=30),
        "lines": [
            {
                "description": "Widget A",
                "quantity": "10",
                "unit": "pcs",
                "unit_price": "2.5",
            }
        ],
    }
    payload.update(overrides)
    return CustomerQuoteRevisionCreate.model_validate(payload)


def test_validator_accepts_a_future_validity_date() -> None:
    revision = _revision()
    assert revision.valid_until == TODAY + timedelta(days=30)


def test_validity_ending_today_is_still_usable() -> None:
    assert _revision(valid_until=TODAY).valid_until == TODAY


def test_past_validity_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="valid_until cannot be in the past"):
        _revision(valid_until=TODAY - timedelta(days=1))


def test_validity_before_the_quotation_date_is_rejected() -> None:
    quoted_on = TODAY + timedelta(days=10)
    with pytest.raises(ValidationError, match="valid_until cannot be before quoted_on"):
        _revision(quoted_on=quoted_on, valid_until=quoted_on - timedelta(days=1))


def test_validity_matching_the_quotation_date_is_rejected_when_it_expired() -> None:
    quoted_on = date(2024, 1, 1)
    with pytest.raises(ValidationError, match="valid_until cannot be in the past"):
        _revision(quoted_on=quoted_on, valid_until=quoted_on)
