import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4, allow_inf_nan=False)]
Quantity = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=6, allow_inf_nan=False)]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class InputModel(BaseModel):
    """Base for client-supplied payloads: unknown fields are rejected.

    Server-managed fields (organization_id, actor ids, status transitions, timestamps, audit
    metadata) are deliberately absent from input models, so ``extra="forbid"`` makes a client
    attempt to set them a validation error rather than a silently ignored value.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class OutputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, frozen=True)

    id: uuid.UUID
    organization_id: uuid.UUID


class TimestampedOutput(OutputModel):
    created_at: datetime
