import asyncio
import logging

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from procurement.core.errors import ErrorCode

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])

DB_CHECK_TIMEOUT_SECONDS = 3.0


@router.get("")
async def liveness() -> dict[str, str]:
    """Application availability only; deliberately does not touch the database."""
    return {"status": "ok"}


@router.get("/db")
async def database(request: Request, response: Response) -> dict[str, str]:
    """Database connectivity, reported separately from liveness."""
    engine: AsyncEngine = request.app.state.engine
    try:
        async with asyncio.timeout(DB_CHECK_TIMEOUT_SECONDS):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.error("database health check failed", extra={"error_type": type(exc).__name__})
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "error_code": ErrorCode.DB_UNAVAILABLE}
    return {"status": "ok"}
