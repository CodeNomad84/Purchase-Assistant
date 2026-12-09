"""Automatic discovery after an import is confirmed: the "upload -> offers" path, without retyping.

Confirmation must not wait for the web, so this runs as a FastAPI background task on its own
database session, after the response has been sent. It reuses :class:`FromImportSearch`, so an
automatic run is exactly the run a member would get by hand: one search per created product, each
with its own cache row, audit line and history entry, and the same engine-selection rules.

Promises:
* Best effort and never fatal. The caller already has its response; a failure is logged, not raised.
* Permission is re-checked here rather than assumed: a background job outlives the request that
  scheduled it, and search runs may trigger paid provider calls.
* Bounded by ``SEARCH_AUTO_DISCOVER_MAX_PRODUCTS`` (one provider call per product).
* Switched off entirely with ``SEARCH_AUTO_DISCOVER_ON_IMPORT=false``.
"""

import logging
import uuid

from fastapi import FastAPI

from procurement.api.deps import Principal
from procurement.core.errors import AppError
from procurement.services.search.from_import import FromImportSearch

logger = logging.getLogger(__name__)

SEARCH_PERMISSION = "search.run"


async def discover_after_import(app: FastAPI, principal: Principal, job_id: uuid.UUID) -> None:
    """Search the web for what this import created. Called via ``BackgroundTasks``."""
    settings = app.state.settings
    if not settings.search_auto_discover_on_import:
        return
    if SEARCH_PERMISSION not in principal.permissions:
        logger.info(
            "auto discovery skipped",
            extra={"job_id": str(job_id), "reason": "importer lacks search.run"},
        )
        return
    max_products = min(max(settings.search_auto_discover_max_products, 1), 10)
    paid = app.state.search_provider
    free = getattr(app.state, "free_search_provider", None)
    async with app.state.sessionmaker() as session:
        try:
            result = await FromImportSearch(session, principal, settings, paid, free).run(
                job_id, mode=None, max_products=max_products, external=True
            )
            await session.commit()
        except AppError as exc:
            await session.rollback()
            logger.info(
                "auto discovery stopped",
                extra={"job_id": str(job_id), "code": exc.code.value, "detail": exc.message},
            )
        except Exception:
            # Never re-raised: a background failure must not look like a failed confirmation.
            await session.rollback()
            logger.exception("auto discovery crashed", extra={"job_id": str(job_id)})
        else:
            logger.info(
                "auto discovery finished",
                extra={
                    "job_id": str(job_id),
                    "searched": result.searched,
                    "failed": result.failed,
                    "engine": paid.name,
                },
            )
