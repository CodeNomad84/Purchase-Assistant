"""The grounding bundle: the only facts the assistant may use, and its no-model fallback."""

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal as D

from procurement.schemas.alerts import AlertCounts, AlertItem, AlertsOut
from procurement.schemas.assistant import AttachmentSummary
from procurement.schemas.dashboard import ActivityItem, DashboardOut, PriceSpread
from procurement.services.assistant import context
from procurement.services.assistant.context import MAX_PROMPT_CHARS, MAX_SOURCES, Bundle

TODAY = date(2026, 3, 10)
NOW = datetime(2026, 3, 10, 9, 30, tzinfo=UTC)


def alert(**kw: object) -> AlertItem:
    base: dict[str, object] = {
        "id": f"rfq_due_soon:{uuid.uuid4()}",
        "kind": "rfq_due_soon",
        "severity": "warning",
        "entity_type": "inquiry",
        "entity_id": uuid.uuid4(),
        "href": "/rfqs/abc",
        "reference": "RFQ-2026-001",
        "counterparty": None,
        "due_on": date(2026, 3, 12),
        "days_remaining": 2,
        "age_days": None,
        "amount": None,
        "currency": None,
        "message": "RFQ-2026-001: no supplier quotation yet; needed by 2026-03-12 (due in 2 days).",
    }
    base.update(kw)
    return AlertItem.model_validate(base)


def alerts_out(items: list[AlertItem], within_days: int = 7) -> AlertsOut:
    return AlertsOut(
        generated_at=NOW,
        within_days=within_days,
        total=len(items),
        counts=AlertCounts(
            critical=sum(1 for i in items if i.severity == "critical"),
            warning=sum(1 for i in items if i.severity == "warning"),
            info=sum(1 for i in items if i.severity == "info"),
        ),
        items=items,
    )


def dashboard(
    *, spreads: list[PriceSpread] | None = None, activity: list[ActivityItem] | None = None
) -> DashboardOut:
    return DashboardOut(
        is_demo_environment=False,
        total_requests=6,
        awaiting_review=3,
        pending_approvals=2,
        supplier_candidates=2,
        products=12,
        price_spreads=spreads or [],
        recent_activity=activity or [],
    )


def spread(product: str = "Hex bolt M10x50 A2 stainless") -> PriceSpread:
    return PriceSpread(
        product_id=uuid.uuid4(),
        product_name=product,
        currency="EUR",
        supplier_count=2,
        lowest=D("0.2900"),
        highest=D("0.3500"),
        spread_percent=D("20.7"),
    )


def activity() -> ActivityItem:
    return ActivityItem(
        id=uuid.uuid4(),
        action="inquiry.created",
        entity_type="inquiry",
        entity_id=uuid.uuid4(),
        actor_name="Omar Haddad",
        summary="Created RFQ-2026-001",
        created_at=NOW,
    )


def attachment() -> AttachmentSummary:
    return AttachmentSummary(
        filename="quote.xlsx",
        sha256="a" * 64,
        doc_type="supplier_quotation",
        confidence=0.87,
        method="rules",
        line_count=4,
        estimated_total="1234.5600",
        currency="EUR",
        reasons=["header row found"],
    )


def bundle(
    *,
    items: list[AlertItem] | None = None,
    spreads: list[PriceSpread] | None = None,
    activity_items: list[ActivityItem] | None = None,
    attachment_summary: AttachmentSummary | None = None,
) -> Bundle:
    return Bundle(
        organization_name="Northwind (DEMO)",
        generated_at=NOW,
        within_days=7,
        alerts=alerts_out(items or []),
        dashboard=dashboard(spreads=spreads, activity=activity_items),
        attachment=attachment_summary,
    )


def test_payload_carries_counts_and_decimal_text_never_a_float() -> None:
    facts = bundle(items=[alert()], spreads=[spread()], activity_items=[activity()]).payload()
    assert facts["organization"] == "Northwind (DEMO)"
    assert facts["today"] == "2026-03-10"
    counts = facts["counts"]
    assert isinstance(counts, dict)
    assert counts["procurement_requests"] == 6 and counts["approvals_pending"] == 2
    spreads = facts["price_spreads"]
    assert isinstance(spreads, list)
    # Exact decimal text: no float, no scientific notation, no rounding.
    assert spreads[0]["lowest"] == "0.2900" and spreads[0]["spread_percent"] == "20.7"
    alert_facts = facts["alerts"]
    assert isinstance(alert_facts, dict)
    assert alert_facts["total"] == 1 and alert_facts["warning"] == 1


def test_payload_is_bounded_and_reports_truncation() -> None:
    facts = bundle(items=[alert() for _ in range(30)]).payload(alert_limit=5)
    alert_facts = facts["alerts"]
    assert isinstance(alert_facts, dict)
    assert len(alert_facts["items"]) == 5
    assert alert_facts["truncated"] is True and alert_facts["total"] == 30


def test_prompt_text_is_json_and_stays_inside_the_character_cap() -> None:
    items = [alert(message="x" * 400) for _ in range(40)]
    text = bundle(
        items=items, spreads=[spread()] * 5, activity_items=[activity()] * 8
    ).prompt_text()
    assert len(text) <= MAX_PROMPT_CHARS
    decoded = json.loads(text)
    assert decoded["counts"]["products_in_catalog"] == 12


def test_prompt_text_drops_optional_sections_rather_than_exceeding_the_cap(
    monkeypatch: object,
) -> None:
    monkeypatch.setattr(context, "MAX_PROMPT_CHARS", 600)  # type: ignore[attr-defined]
    items = [alert(message="y" * 400) for _ in range(20)]
    text = bundle(
        items=items, spreads=[spread()] * 5, activity_items=[activity()] * 8
    ).prompt_text()
    assert len(text) <= 600
    decoded = json.loads(text)
    # The facts that identify the record set survive; optional detail is what gets dropped.
    assert decoded["counts"]["procurement_requests"] == 6
    assert "recent_activity" not in decoded and "price_spreads" not in decoded


def test_digest_is_computable_without_any_model() -> None:
    body = "\n".join(bundle(items=[alert()], spreads=[spread()]).digest())
    assert "6 procurement request(s)" in body
    assert "1 follow-up alert(s) inside the next 7 day(s)" in body
    assert "RFQ-2026-001" in body
    assert "0.2900 to 0.3500" in body


def test_empty_board_says_nothing_is_stored_in_the_window_not_that_nothing_exists() -> None:
    body = "\n".join(bundle().digest())
    assert "No stored deadline or validity date falls inside the next 7 day(s)." in body
    assert "alert(s)" not in body


def test_deterministic_answer_prefixes_the_notice() -> None:
    answer = bundle().deterministic_answer("The AI service did not answer.")
    assert answer.startswith("The AI service did not answer.\n\nStored records for")
    assert bundle().deterministic_answer() == "\n".join(bundle().digest())


def test_attachment_is_described_as_a_preview_only() -> None:
    body = "\n".join(bundle(attachment_summary=attachment()).digest())
    assert "quote.xlsx" in body and "supplier_quotation" in body
    assert "estimated total of EUR 1234.5600" in body
    assert "Nothing has been imported yet." in body


def test_sources_point_at_the_page_that_proves_each_figure_and_are_capped() -> None:
    items = [alert() for _ in range(30)]
    sources = bundle(attachment_summary=attachment(), items=items, spreads=[spread()]).sources()
    assert len(sources) <= MAX_SOURCES
    kinds = {source.kind for source in sources}
    assert kinds == {"count", "price_spread", "alert", "attachment"}
    alert_source = next(s for s in sources if s.kind == "alert")
    assert alert_source.href == "/rfqs/abc"
    assert sources[-1].label == "quote.xlsx"
