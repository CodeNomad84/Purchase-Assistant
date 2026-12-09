"""The grounding bundle: every fact the assistant may use, computed before any model call.

The model never touches the database. It receives this object serialized to JSON, and the
deterministic fallback answer is rendered from the same object - so an answer produced with the AI
switched off and one produced with it on describe exactly the same stored records, in the same
Decimal representation, without a single recomputation.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.schemas.alerts import AlertItem, AlertsOut
from procurement.schemas.assistant import AttachmentSummary, ChatSource
from procurement.schemas.dashboard import DashboardOut, PriceSpread
from procurement.services.alerts.service import DEFAULT_WITHIN_DAYS, AlertService
from procurement.services.dashboard import build_dashboard

# The context is bounded so a large tenant cannot turn one question into a huge prompt.
MAX_PROMPT_ALERTS = 20
MAX_PROMPT_ACTIVITY = 8
MAX_PROMPT_SPREADS = 5
MAX_PROMPT_CHARS = 14_000
# How many alerts the deterministic digest spells out before it defers to the board.
MAX_ANSWER_ALERTS = 6
MAX_SOURCES = 20


def money(value: Decimal) -> str:
    """Exact stored decimal text; never a float, never rounded here."""
    return format(value, "f")


def _alert_facts(alert: AlertItem) -> dict[str, object]:
    return {
        "id": alert.id,
        "kind": alert.kind,
        "severity": alert.severity,
        "reference": alert.reference,
        "counterparty": alert.counterparty,
        "due_on": alert.due_on.isoformat() if alert.due_on else None,
        "days_remaining": alert.days_remaining,
        "age_days": alert.age_days,
        "amount": money(alert.amount) if alert.amount is not None else None,
        "currency": alert.currency,
        "message": alert.message,
    }


def _spread_facts(spread: PriceSpread) -> dict[str, object]:
    return {
        "product": spread.product_name,
        "currency": spread.currency,
        "suppliers": spread.supplier_count,
        "lowest": money(spread.lowest),
        "highest": money(spread.highest),
        "spread_percent": money(spread.spread_percent),
    }


def _attachment_facts(attachment: AttachmentSummary) -> dict[str, object]:
    return {
        "filename": attachment.filename,
        "doc_type": attachment.doc_type,
        "confidence": round(attachment.confidence, 2),
        "read_by": attachment.method,
        "line_count": attachment.line_count,
        "estimated_total": attachment.estimated_total,
        "currency": attachment.currency,
        "reasons": attachment.reasons,
        "note": (
            "Preview only: nothing has been imported. The estimate is what the document "
            "prints, not a recomputed total."
        ),
    }


@dataclass(frozen=True)
class Bundle:
    organization_name: str
    generated_at: datetime
    within_days: int
    alerts: AlertsOut
    dashboard: DashboardOut
    attachment: AttachmentSummary | None = None

    # ---------------------------------------------------------------- model-facing facts
    def payload(
        self,
        *,
        alert_limit: int = MAX_PROMPT_ALERTS,
        include_spreads: bool = True,
        include_activity: bool = True,
    ) -> dict[str, object]:
        dashboard = self.dashboard
        facts: dict[str, object] = {
            "organization": self.organization_name,
            "today": self.generated_at.date().isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "alert_window_days": self.within_days,
            "counts": {
                "procurement_requests": dashboard.total_requests,
                "requests_awaiting_review": dashboard.awaiting_review,
                "approvals_pending": dashboard.pending_approvals,
                "supplier_candidates": dashboard.supplier_candidates,
                "products_in_catalog": dashboard.products,
            },
            "alerts": {
                "total": self.alerts.total,
                "critical": self.alerts.counts.critical,
                "warning": self.alerts.counts.warning,
                "info": self.alerts.counts.info,
                "items": [_alert_facts(item) for item in self.alerts.items[:alert_limit]],
                "truncated": self.alerts.total > alert_limit,
            },
        }
        if include_spreads:
            facts["price_spreads"] = [
                _spread_facts(spread) for spread in dashboard.price_spreads[:MAX_PROMPT_SPREADS]
            ]
        if include_activity:
            facts["recent_activity"] = [
                {
                    "at": item.created_at.isoformat(),
                    "summary": item.summary,
                    "actor": item.actor_name,
                }
                for item in dashboard.recent_activity[:MAX_PROMPT_ACTIVITY]
            ]
        if self.attachment is not None:
            facts["attachment"] = _attachment_facts(self.attachment)
        return facts

    def prompt_text(self) -> str:
        """Serialized facts, shrunk section by section so it always stays valid JSON."""
        variants = (
            (MAX_PROMPT_ALERTS, True, True),
            (MAX_PROMPT_ALERTS, True, False),
            (MAX_PROMPT_ALERTS // 2, False, False),
            (0, False, False),
        )
        text = ""
        for alert_limit, include_spreads, include_activity in variants:
            text = json.dumps(
                self.payload(
                    alert_limit=alert_limit,
                    include_spreads=include_spreads,
                    include_activity=include_activity,
                ),
                ensure_ascii=False,
            )
            if len(text) <= MAX_PROMPT_CHARS:
                return text
        return text

    # ------------------------------------------------------------------ deterministic answer
    def digest(self) -> list[str]:
        """Factual English lines buildable with no model at all (also the fallback answer)."""
        dashboard = self.dashboard
        alerts = self.alerts
        lines = [
            f"Stored records for {self.organization_name}: {dashboard.total_requests} procurement "
            f"request(s), {dashboard.awaiting_review} awaiting category-manager review, "
            f"{dashboard.pending_approvals} waiting approval, "
            f"{dashboard.supplier_candidates} supplier candidate(s), "
            f"{dashboard.products} product(s) in the catalog.",
        ]
        if alerts.total == 0:
            lines.append(
                f"No stored deadline or validity date falls inside the next "
                f"{self.within_days} day(s)."
            )
        else:
            lines.append(
                f"{alerts.total} follow-up alert(s) inside the next {self.within_days} day(s): "
                f"{alerts.counts.critical} critical, {alerts.counts.warning} warning, "
                f"{alerts.counts.info} info."
            )
            shown = alerts.items[:MAX_ANSWER_ALERTS]
            lines.extend(f"- {item.message}" for item in shown)
            if alerts.total > len(shown):
                lines.append(f"- {alerts.total - len(shown)} more alert(s) on the dashboard board.")
        if dashboard.price_spreads:
            top = dashboard.price_spreads[0]
            lines.append(
                f"Widest same-currency price spread: {top.product_name} ({top.currency}) "
                f"{money(top.lowest)} to {money(top.highest)}, {money(top.spread_percent)}% "
                f"across {top.supplier_count} supplier(s)."
            )
        if self.attachment is not None:
            attachment = self.attachment
            total = (
                f" an estimated total of {attachment.currency} {attachment.estimated_total}"
                if attachment.estimated_total and attachment.currency
                else " no printed total"
            )
            lines.append(
                f"Attached file {attachment.filename} was read as {attachment.doc_type} "
                f"({attachment.method}, confidence {round(attachment.confidence * 100)}%) with "
                f"{attachment.line_count} line(s) and{total}. Nothing has been imported yet."
            )
        return lines

    def deterministic_answer(self, notice: str | None = None) -> str:
        body = "\n".join(self.digest())
        return f"{notice}\n\n{body}" if notice else body

    # ---------------------------------------------------------------------------- provenance
    def sources(self) -> list[ChatSource]:
        dashboard = self.dashboard
        sources = [
            ChatSource(
                kind="count",
                label=f"{dashboard.total_requests} procurement request(s)",
                href="/rfqs",
            ),
            ChatSource(
                kind="count",
                label=f"{dashboard.awaiting_review} request(s) awaiting review",
                href="/review",
            ),
            ChatSource(
                kind="count",
                label=f"{dashboard.supplier_candidates} supplier candidate(s)",
                href="/discovery",
            ),
        ]
        sources.extend(
            ChatSource(
                kind="price_spread",
                label=(
                    f"{spread.product_name} ({spread.currency}) "
                    f"{money(spread.lowest)}-{money(spread.highest)}"
                ),
                href=f"/catalog/{spread.product_id}",
            )
            for spread in dashboard.price_spreads[:3]
        )
        sources.extend(
            ChatSource(kind="alert", label=item.message, href=item.href)
            for item in self.alerts.items[:8]
        )
        if self.attachment is not None:
            sources.append(
                ChatSource(
                    kind="attachment",
                    label=self.attachment.filename,
                    href=self.attachment.href,
                )
            )
        return sources[:MAX_SOURCES]


async def build_bundle(
    session: AsyncSession,
    principal: Principal,
    *,
    within_days: int = DEFAULT_WITHIN_DAYS,
    attachment: AttachmentSummary | None = None,
    today: date | None = None,
) -> Bundle:
    """Collect everything the assistant may say. Deterministic: SQL and Decimal only."""
    alerts = await AlertService(session, principal, today=today).collect(within_days=within_days)
    dashboard = await build_dashboard(session, principal.organization_id)
    return Bundle(
        organization_name=principal.organization_name,
        generated_at=utcnow(),
        within_days=within_days,
        alerts=alerts,
        dashboard=dashboard,
        attachment=attachment,
    )
