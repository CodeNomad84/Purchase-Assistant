import uuid
from datetime import datetime
from typing import Any

from procurement.models.enums import OutboxStatus
from procurement.schemas.common import OutputModel


class AuditLogRead(OutputModel):
    """Audit entries are written only by server code; there is intentionally no input schema."""

    actor_user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    details: dict[str, Any]
    created_at: datetime


class OutboxEventRead(OutputModel):
    aggregate_type: str
    aggregate_id: uuid.UUID
    event_type: str
    status: OutboxStatus
    attempts: int
    created_at: datetime
