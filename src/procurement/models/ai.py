import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import Base, created_at_col, uuid_pk


class AiUsageLog(Base):
    """One metered AI call. Token counts come from the provider, never from an estimate.

    Rows are written for every completed call, including calls that later fail schema
    validation, because the tokens were already spent. Nothing here contains prompt text,
    model output, or a provider key.
    """

    __tablename__ = "ai_usage_logs"

    #: Operations are stable, coarse labels so a provider/model change does not break reports.
    OPERATIONS = ("import_detect",)

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    operation: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(120))
    #: "byok" when the organization's own key was used, "platform" otherwise.
    key_source: Mapped[str] = mapped_column(
        String(20), default="platform", server_default="platform"
    )
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        Index("ix_ai_usage_logs_organization_id_created_at", "organization_id", "created_at"),
    )
