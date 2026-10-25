import uuid

from sqlalchemy.ext.asyncio import AsyncSession


class TenantRepository:
    """Base for repositories bound to exactly one organization.

    ``organization_id`` must come from the authenticated principal's verified membership
    (server-side), never from request payloads. Every query below filters on it, and the
    database's composite foreign keys independently refuse cross-tenant references.
    """

    def __init__(self, session: AsyncSession, organization_id: uuid.UUID) -> None:
        self._session = session
        self._org = organization_id

    @property
    def organization_id(self) -> uuid.UUID:
        return self._org
