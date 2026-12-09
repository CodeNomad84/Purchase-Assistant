"""The date rules behind the follow-up board: fixed inputs, so the verdicts are pure."""

from datetime import date, datetime

import pytest

from procurement.services.alerts.rules import (
    SEVERITY_RANK,
    age_severity,
    days_since,
    days_until,
    due_phrase,
    due_severity,
)

TODAY = date(2026, 3, 10)


@pytest.mark.parametrize(
    ("due_on", "expected"),
    [
        (date(2026, 3, 10), 0),
        (date(2026, 3, 13), 3),
        (date(2026, 3, 8), -2),
    ],
)
def test_days_until_is_signed_and_exact(due_on: date, expected: int) -> None:
    assert days_until(TODAY, due_on) == expected


def test_days_since_counts_whole_days_and_never_goes_negative() -> None:
    assert days_since(TODAY, datetime(2026, 3, 8, 23, 59)) == 2
    assert days_since(TODAY, datetime(2026, 3, 10, 0, 1)) == 0
    # A clock skew in the future must not produce a negative age.
    assert days_since(TODAY, datetime(2026, 3, 20, 12, 0)) == 0


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        (-5, "critical"),  # already past the stored date
        (0, "critical"),  # due today is already critical
        (1, "warning"),
        (2, "warning"),
        (3, "info"),
        (30, "info"),
    ],
)
def test_due_severity_boundaries(remaining: int, expected: str) -> None:
    assert due_severity(remaining) == expected


@pytest.mark.parametrize(
    ("age", "expected"),
    [(0, "info"), (1, "info"), (2, "warning"), (4, "warning"), (5, "critical"), (60, "critical")],
)
def test_age_severity_boundaries(age: int, expected: str) -> None:
    assert age_severity(age, warn_after=2, critical_after=5) == expected


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        (-2, "overdue by 2 days"),
        (-1, "overdue by 1 day"),
        (0, "due today"),
        (1, "due in 1 day"),
        (7, "due in 7 days"),
    ],
)
def test_due_phrase_is_human_readable(remaining: int, expected: str) -> None:
    assert due_phrase(remaining) == expected


def test_critical_sorts_before_warning_before_info() -> None:
    ranks = [SEVERITY_RANK["critical"], SEVERITY_RANK["warning"], SEVERITY_RANK["info"]]
    assert ranks == sorted(ranks) and len(set(ranks)) == 3
