import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from procurement.core.clock import utcnow
from procurement.models import (
    AuditLog,
    OutboxEvent,
    Permission,
    Role,
    RolePermission,
    UserRoleAssignment,
)
from procurement.models.enums import OutboxStatus
from procurement.repositories.base import TenantRepository


class OutboxRepository(TenantRepository):
    async def enqueue(
        self,
        *,
        aggregate_type: str,
        aggregate_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[uuid.UUID, bool]:
        """Insert an event in the caller's transaction. Returns (event_id, created).

        A repeated ``idempotency_key`` returns the existing event instead of duplicating it.
        """
        stmt = (
            pg_insert(OutboxEvent)
            .values(
                organization_id=self._org,
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                event_type=event_type,
                payload=payload,
                idempotency_key=idempotency_key,
                status=OutboxStatus.PENDING,
                available_at=utcnow(),
            )
            .on_conflict_do_nothing(constraint="uq_outbox_events_organization_id_idempotency_key")
            .returning(OutboxEvent.id)
        )
        created_id = (await self._session.execute(stmt)).scalar_one_or_none()
        if created_id is not None:
            return created_id, True
        existing = await self._session.execute(
            select(OutboxEvent.id).where(
                OutboxEvent.organization_id == self._org,
                OutboxEvent.idempotency_key == idempotency_key,
            )
        )
        return existing.scalar_one(), False

    async def claim_pending(self, limit: int = 50) -> Sequence[OutboxEvent]:
        """Claim due events for delivery; SKIP LOCKED lets concurrent workers coexist."""
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.organization_id == self._org,
                OutboxEvent.status.in_([OutboxStatus.PENDING, OutboxStatus.FAILED]),
                OutboxEvent.available_at <= utcnow(),
            )
            .order_by(OutboxEvent.available_at, OutboxEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        events = (await self._session.execute(stmt)).scalars().all()
        if events:
            await self._session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_([e.id for e in events]))
                .values(status=OutboxStatus.PROCESSING, attempts=OutboxEvent.attempts + 1)
            )
        return events


class AuditLogRepository(TenantRepository):
    async def append(
        self,
        *,
        action: str,
        entity_type: str,
        entity_id: uuid.UUID | None,
        actor_user_id: uuid.UUID | None,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            organization_id=self._org,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=request_id,
            details=details or {},
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_for_entity(self, entity_type: str, entity_id: uuid.UUID) -> Sequence[AuditLog]:
        stmt = (
            select(AuditLog)
            .where(
                AuditLog.organization_id == self._org,
                AuditLog.entity_type == entity_type,
                AuditLog.entity_id == entity_id,
            )
            .order_by(AuditLog.created_at, AuditLog.id)
        )
        return (await self._session.execute(stmt)).scalars().all()


class AccessRepository(TenantRepository):
    """Membership/permission lookups scoped to this organization."""

    async def permission_codes(self, user_id: uuid.UUID) -> frozenset[str]:
        stmt = (
            select(Permission.code)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(
                UserRoleAssignment,
                (UserRoleAssignment.role_id == Role.id)
                & (UserRoleAssignment.organization_id == Role.organization_id),
            )
            .where(
                UserRoleAssignment.organization_id == self._org,
                UserRoleAssignment.user_id == user_id,
            )
        )
        return frozenset((await self._session.execute(stmt)).scalars().all())

    async def is_member(self, user_id: uuid.UUID) -> bool:
        stmt = (
            select(UserRoleAssignment.id)
            .where(
                UserRoleAssignment.organization_id == self._org,
                UserRoleAssignment.user_id == user_id,
            )
            .limit(1)
        )
        return (await self._session.execute(stmt)).first() is not None
