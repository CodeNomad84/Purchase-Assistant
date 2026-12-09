"""Pure date rules behind the follow-up board.

No database, no clock of its own and no money arithmetic: the caller supplies ``today`` and the
stored dates, so the same rows produce the same severities in a test and in production. Nothing
here predicts or invents a deadline - a row without a stored date never reaches these functions.
"""

from datetime import date, datetime
from typing import Literal

Severity = Literal["critical", "warning", "info"]

SEVERITY_RANK: dict[Severity, int] = {"critical": 0, "warning": 1, "info": 2}

# A stored date that has arrived (or passed) is critical; the next two days are a warning.
DUE_CRITICAL_DAYS = 0
DUE_WARNING_DAYS = 2

# An approval waiting longer than this is worth chasing; much longer is a blocker.
APPROVAL_WARNING_AGE_DAYS = 2
APPROVAL_CRITICAL_AGE_DAYS = 5

# A request queued for category-manager review for longer than this is worth surfacing.
REVIEW_WARNING_AGE_DAYS = 2
REVIEW_CRITICAL_AGE_DAYS = 7


def days_until(today: date, due_on: date) -> int:
    """Signed distance: negative means the date has passed."""
    return (due_on - today).days


def days_since(today: date, moment: datetime) -> int:
    """Whole days between a stored timestamp and today; never negative."""
    return max(0, (today - moment.date()).days)


def due_severity(remaining: int) -> Severity:
    if remaining <= DUE_CRITICAL_DAYS:
        return "critical"
    if remaining <= DUE_WARNING_DAYS:
        return "warning"
    return "info"


def age_severity(age_days: int, *, warn_after: int, critical_after: int) -> Severity:
    if age_days >= critical_after:
        return "critical"
    if age_days >= warn_after:
        return "warning"
    return "info"


def due_phrase(remaining: int) -> str:
    """Human words for a signed distance, used in the alert text and in the model's context."""
    if remaining < 0:
        days = -remaining
        return f"overdue by {days} day{'' if days == 1 else 's'}"
    if remaining == 0:
        return "due today"
    return f"due in {remaining} day{'' if remaining == 1 else 's'}"
