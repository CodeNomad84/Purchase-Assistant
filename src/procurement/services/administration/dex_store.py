"""Write-through adapter for the bundled Dex identity provider's local password table.

Dex normally owns this table and manages it through its gRPC admin API. That API requires protobuf
stubs and a network hop; for the single operation the platform needs (set a tenant administrator's
password) a narrowly scoped SQL upsert is simpler and fully transactional. The adapter supports both
Dex storage layouts:

* the default SQL storage: ``password`` (singular), e-mail primary key;
* the experimental ent storage: ``passwords`` (plural), same columns.

Only the columns needed for a local login are touched. ``user_id`` is written once at insert time
(Dex derives the OIDC ``sub`` from it) and never changed, so resetting a password cannot orphan an
already-linked application account. ``groups`` is left to the table default / existing value.
"""

from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

_TABLES = ("password", "passwords")


@runtime_checkable
class PasswordStore(Protocol):
    """Minimal surface the administration service depends on (easy to fake in tests)."""

    async def upsert_password(self, email: str, password_hash: bytes, name: str) -> None: ...

    async def close(self) -> None: ...


class DexPasswordStore:
    def __init__(self, url: str, *, connect_timeout: float = 3.0) -> None:
        if not url.startswith("postgresql+asyncpg://"):
            raise ValueError("DEX_PASSWORD_DB_URL must start with postgresql+asyncpg://")
        self._engine: AsyncEngine = create_async_engine(
            url,
            pool_size=2,
            max_overflow=2,
            pool_pre_ping=True,
            connect_args={"timeout": connect_timeout},
        )
        self._table: str | None = None

    async def _resolve_table(self) -> str:
        if self._table is not None:
            return self._table
        async with self._engine.connect() as conn:
            for candidate in _TABLES:
                exists = await conn.scalar(text("SELECT to_regclass(:name)"), {"name": candidate})
                if exists is not None:
                    self._table = candidate
                    return candidate
        raise RuntimeError(
            "Dex password table not found. Start the bundled Dex once so it creates its schema, "
            "or check DEX_PASSWORD_DB_URL."
        )

    async def upsert_password(self, email: str, password_hash: bytes, name: str) -> None:
        table = await self._resolve_table()
        normalized = email.strip().lower()
        username = (normalized.split("@", 1)[0] or normalized)[:200]
        async with self._engine.begin() as conn:
            # The column layout is identical across both storage engines; the table name is the only
            # difference and comes from the fixed allow-list above, never from user input.
            await conn.execute(
                text(
                    f"""
                    INSERT INTO {table} (
                        email, hash, username, name, email_verified, user_id
                    ) VALUES (
                        :email, :hash, :username, :name, TRUE, :user_id
                    )
                    ON CONFLICT (email) DO UPDATE SET
                        hash = EXCLUDED.hash,
                        name = EXCLUDED.name,
                        email_verified = TRUE
                    """
                ),
                {
                    "email": normalized,
                    "hash": password_hash,
                    "username": username,
                    "name": name[:200],
                    "user_id": str(uuid.uuid4()),
                },
            )

    async def close(self) -> None:
        await self._engine.dispose()


class InMemoryPasswordStore:
    """Test double: records the last bcrypt hash per address."""

    def __init__(self) -> None:
        self.passwords: dict[str, bytes] = {}

    async def upsert_password(self, email: str, password_hash: bytes, name: str) -> None:
        self.passwords[email.strip().lower()] = password_hash

    async def close(self) -> None:
        return None
