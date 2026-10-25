"""Display state for a listing's availability. Pure and deterministic.

A listing, a search snippet or a historical quotation is never proof of stock. A positive or
negative state needs an explicit evidence statement with its source URL, and is only "current"
while the evidence is inside its validity window; afterwards it is STALE (revalidate).
"""

from dataclasses import dataclass
from datetime import datetime

from procurement.models.enums import AvailabilityStatus

LABEL_NOT_VERIFIED = "Listing found; stock not verified"
LABEL_UNKNOWN = "Availability unknown"
LABEL_STALE = "Stale: previous evidence needs revalidation"


@dataclass(frozen=True)
class CheckView:
    status: AvailabilityStatus  # as observed when checked
    evidence: str | None
    source_url: str | None
    checked_at: datetime
    valid_until: datetime | None


def derive_state(
    check: CheckView | None, *, provider_checks_availability: bool, now: datetime
) -> tuple[AvailabilityStatus, str]:
    if check is None:
        label = LABEL_UNKNOWN if provider_checks_availability else LABEL_NOT_VERIFIED
        return AvailabilityStatus.UNKNOWN, label
    if check.status not in (AvailabilityStatus.AVAILABLE, AvailabilityStatus.UNAVAILABLE):
        return AvailabilityStatus.UNKNOWN, LABEL_UNKNOWN
    if not check.evidence or not check.source_url:
        return AvailabilityStatus.UNKNOWN, LABEL_UNKNOWN  # no supporting evidence => no claim
    if check.valid_until is None or now > check.valid_until:
        return AvailabilityStatus.STALE, LABEL_STALE
    word = "Available" if check.status is AvailabilityStatus.AVAILABLE else "Unavailable"
    return check.status, f"{word} (evidence checked {check.checked_at:%Y-%m-%d %H:%M} UTC)"
