"""Grounded chat: deterministic facts first, one model call second, validated answer last.

The order matters and is not negotiable:

1. ``build_bundle`` runs org-scoped SQL and Decimal arithmetic (counts, spreads, alerts, the
   attachment's detection). This is the only source of numbers.
2. ``AiMeter`` resolves a key and the quota, so a disabled or exhausted organization still gets a
   deterministic answer instead of an error.
3. ``complete_json`` asks the model to phrase those facts, with the context as its whole world.
4. The reply is validated against a strict schema; an unusable reply is discarded, logged (its
   tokens were already spent) and replaced by the deterministic digest.

Every call - answered, refused, rejected or unavailable - is metered and audited. The question text
itself is never stored, only its length.
"""

import logging
from typing import Literal

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.config import Settings
from procurement.models import AuditLog
from procurement.schemas.assistant import (
    MAX_ANSWER_CHARS,
    AttachmentSummary,
    ChatModelAnswer,
    ChatReply,
    ChatTrace,
)
from procurement.schemas.imports import DocDetection
from procurement.services.ai.chat import AiUnavailableError, complete_json
from procurement.services.ai.metering import PROVIDER, AiMeter, AiUsage
from procurement.services.assistant.context import Bundle, build_bundle
from procurement.services.assistant.prompt import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    SYSTEM_PROMPT,
    USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

CHAT_PERMISSION = "catalog.read"
OPERATION = "assistant.chat"

NOT_CONFIGURED_NOTE = "This is a deterministic summary of stored records, not a model reply."
UNAVAILABLE_NOTE = (
    "The AI service did not answer. This is a deterministic summary of stored records."
)
REJECTED_NOTE = "The model's reply did not match the answer schema and was discarded."
UNGROUNDED_NOTE = "The model reported that the stored records do not answer this question."


def attachment_summary(detection: DocDetection) -> AttachmentSummary:
    """A preview card for a chat attachment. Nothing here is imported or committed."""
    return AttachmentSummary(
        filename=detection.filename,
        sha256=detection.sha256,
        doc_type=detection.doc_type,
        confidence=detection.confidence,
        method=detection.method,
        line_count=len(detection.lines),
        estimated_total=detection.estimated_total,
        currency=detection.metadata.currency,
        reasons=detection.reasons,
    )


class AssistantService:
    def __init__(self, session: AsyncSession, principal: Principal, settings: Settings) -> None:
        self._s = session
        self._p = principal
        self._settings = settings

    async def chat(
        self,
        message: str,
        *,
        attachment: AttachmentSummary | None = None,
        within_days: int = 7,
    ) -> ChatReply:
        self._p.require(CHAT_PERMISSION)
        bundle = await build_bundle(
            self._s, self._p, within_days=within_days, attachment=attachment
        )
        meter = AiMeter(self._s, self._settings, self._p.organization_id, self._p.user_id)
        resolution = await meter.prepare()
        runtime = resolution.runtime
        if runtime is None or not runtime.has_text:
            reply = self._digest_reply(
                bundle,
                notice=f"{resolution.reason or 'No text model is configured.'} "
                f"{NOT_CONFIGURED_NOTE}",
                outcome="not_configured",
                error=None,
                model=self._settings.ai_model,
            )
            await self._audit(message, reply)
            await self._s.commit()
            return reply

        usage: list[AiUsage] = []
        try:
            raw = await complete_json(
                self._settings,
                runtime,
                system=SYSTEM_PROMPT,
                user=USER_TEMPLATE.format(question=message, context=bundle.prompt_text()),
                usage_out=usage,
            )
        except AiUnavailableError as exc:
            # The tokens of a failed call are still logged: they were already spent upstream.
            meter.record(OPERATION, runtime, runtime.text_model, usage[0] if usage else None)
            reply = self._digest_reply(
                bundle,
                notice=f"{UNAVAILABLE_NOTE} ({exc})",
                outcome="unavailable",
                error=str(exc),
                model=runtime.text_model,
            )
        else:
            meter.record(OPERATION, runtime, runtime.text_model, usage[0] if usage else None)
            reply = self._validated_reply(raw, bundle, runtime.text_model)
        await self._audit(message, reply)
        await self._s.commit()
        return reply

    # ------------------------------------------------------------------------------ internals
    def _digest_reply(
        self,
        bundle: Bundle,
        *,
        notice: str,
        outcome: Literal["unavailable", "not_configured", "rejected"],
        error: str | None,
        model: str,
    ) -> ChatReply:
        """No usable model answer: say so, then give the facts deterministic code already has."""
        return ChatReply(
            answer=bundle.deterministic_answer()[:MAX_ANSWER_CHARS],
            mode="deterministic",
            grounded=True,
            notice=notice,
            sources=bundle.sources(),
            attachment=bundle.attachment,
            trace=ChatTrace(
                provider=PROVIDER,
                model=model,
                prompt_version=PROMPT_VERSION,
                schema_version=SCHEMA_VERSION,
                outcome=outcome,
                error=error,
            ),
        )

    def _validated_reply(self, raw: dict[str, object], bundle: Bundle, model: str) -> ChatReply:
        try:
            answer = ChatModelAnswer.model_validate(raw)
        except ValidationError as exc:
            logger.info(
                "assistant reply did not match the schema",
                extra={"operation": OPERATION, "problems": exc.error_count()},
            )
            return self._digest_reply(
                bundle,
                notice=f"{REJECTED_NOTE} {UNAVAILABLE_NOTE}",
                outcome="rejected",
                error=f"reply did not match the schema: {exc.error_count()} problem(s)",
                model=model,
            )
        if answer.grounded:
            notice: str | None = None
        else:
            # A refusal is the correct, honest answer; it is shown as the model's words.
            notice = UNGROUNDED_NOTE
        return ChatReply(
            answer=answer.answer,
            mode="ai",
            grounded=answer.grounded,
            notice=notice,
            sources=bundle.sources(),
            attachment=bundle.attachment,
            trace=ChatTrace(
                provider=PROVIDER,
                model=model,
                prompt_version=PROMPT_VERSION,
                schema_version=SCHEMA_VERSION,
                outcome="accepted",
                error=None,
            ),
        )

    async def _audit(self, message: str, reply: ChatReply) -> None:
        """Audit the exchange without storing what the user asked (length and mode only)."""
        self._s.add(
            AuditLog(
                organization_id=self._p.organization_id,
                actor_user_id=self._p.user_id,
                action="assistant.chat",
                entity_type="assistant",
                entity_id=None,
                details={
                    "mode": reply.mode,
                    "outcome": reply.trace.outcome,
                    "question_chars": len(message),
                    "answer_chars": len(reply.answer),
                    "sources": len(reply.sources),
                    "attachment": reply.attachment.filename if reply.attachment else None,
                    "model": reply.trace.model,
                    "prompt_version": PROMPT_VERSION,
                    "schema_version": SCHEMA_VERSION,
                },
            )
        )
