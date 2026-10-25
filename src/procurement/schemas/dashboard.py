import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PriceSpread(_Out):
    """Lowest vs highest latest-per-supplier price for one product in ONE currency.

    Never mixes currencies: no exchange rate is available, so none is assumed.
    """

    product_id: uuid.UUID
    product_name: str
    currency: str
    supplier_count: int
    lowest: Decimal
    highest: Decimal
    spread_percent: Decimal


class ActivityItem(_Out):
    id: uuid.UUID
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    actor_name: str | None
    summary: str
    created_at: datetime


class DashboardOut(_Out):
    is_demo_environment: bool
    total_requests: int
    awaiting_review: int
    pending_approvals: int
    supplier_candidates: int
    products: int
    price_spreads: list[PriceSpread]
    recent_activity: list[ActivityItem]


class MeOut(_Out):
    user_id: uuid.UUID
    email: str
    display_name: str
    organization_id: uuid.UUID
    organization_name: str
    roles: list[str]
    permissions: list[str]
    auth_mode: str


class DevUserOut(_Out):
    email: str
    display_name: str
    roles: list[str]
