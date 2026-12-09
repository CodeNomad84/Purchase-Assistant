# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""The grounded assistant against a real PostgreSQL.

Exactly two seams are replaced: the provider transport (a fake ``complete_json``) and key
resolution (a fixed platform runtime). Everything else runs for real - the context bundle, the
alert board, the dashboard, the meter, the audit trail and the reply schema - so these tests pin
the contract the product depends on: an answer is never more than the stored records say, and every
exchange (answered, refused, rejected, unavailable) leaves a trace that contains no question text.
"""

import hashlib
import json
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from procurement.api.assistant import DEFAULT_ATTACHMENT_QUESTION
from procurement.core.clock import utcnow
from procurement.models import (
    AiUsageLog,
    AuditLog,
    ImportJob,
    Inquiry,
    LineItem,
    OrganizationMembership,
    Role,
    SourceDocument,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import InquiryStatus
from procurement.services.ai import metering
from procurement.services.assistant import service as assistant_service
from procurement.services.assistant.context import MAX_PROMPT_CHARS
from tests.integration.workflow_support import World, hdr, world  # noqa: F401 - fixture

CHAT = "/api/v1/assistant/chat"
CHAT_FILE = "/api/v1/assistant/chat/file"
MANAGER = "maria.keller@demo.example"  # category manager: catalog.read + catalog.import
OTHER_ADMIN = "boss@other.example"  # first administrator of the second tenant
MODEL = "grounded-test-model"
QUESTION = "What needs my attention this week?"
# Headers a real supplier quotation uses, so the deterministic classifier reads it without a model.
QUOTATION_CSV = (
    b"Description,Quantity,Unit Price,Currency\n"
    b"Hex bolt M10x50,100,1.25,EUR\n"
    b"Washer M10,200,0.05,EUR\n"
)


class FakeModel:
    """The provider seam: records the prompt, reports usage, returns whatever the test decides."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {}
        self.usage = metering.AiUsage(120, 30, 150)

    async def __call__(
        self,
        settings: Any,
        runtime: metering.AiRuntime,
        *,
        system: str,
        user: str,
        usage_out: list[metering.AiUsage] | None = None,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "system": system,
                "prompt": user,
                "question": user.split("\n\n<context>", 1)[0].removeprefix(
                    "Question from the user:\n"
                ),
                "context": json.loads(user.split("<context>", 1)[1].split("</context>", 1)[0]),
                "runtime": runtime,
            }
        )
        if usage_out is not None:
            usage_out.append(self.usage)  # what a real provider reports, before validation
        return self.reply


def fake_runtime() -> metering.AiRuntime:
    """A key that never leaves this process: the transport itself is faked above."""
    return metering.AiRuntime(
        api_base="https://ai.example/v1",
        api_key="test-key",
        text_model=MODEL,
        vision_model="",
        key_source="platform",
    )


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    """Turns the model on. The fake is at the transport seam, so metering and validation are real."""
    fake = FakeModel()
    monkeypatch.setattr(metering, "platform_runtime", lambda _settings: fake_runtime())
    monkeypatch.setattr(assistant_service, "complete_json", fake)
    return fake


async def count(world: World, model: type) -> int:
    async with world.sm() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def audits(world: World, action: str) -> list[AuditLog]:
    async with world.sm() as s:
        return list((await s.execute(select(AuditLog).where(AuditLog.action == action))).scalars())


async def due_inquiry(
    world: World, reference: str, *, org: uuid.UUID | None = None, days: int = 1
) -> uuid.UUID:
    """An open request whose stored ``needed_by`` date is ``days`` from today, with no quotation."""
    async with world.sm() as s, s.begin():
        inquiry = Inquiry(
            organization_id=org or world.org,
            reference=reference,
            title=reference,
            status=InquiryStatus.OPEN,
        )
        s.add(inquiry)
        await s.flush()
        s.add(
            LineItem(
                organization_id=org or world.org,
                inquiry_id=inquiry.id,
                line_number=1,
                description="Hex bolt M10",
                quantity=Decimal("100"),
                unit="pcs",
                needed_by=utcnow().date() + timedelta(days=days),
            )
        )
        return inquiry.id


async def permissionless_member(world: World, email: str) -> dict[str, str]:
    """A member of the demo organization whose role grants nothing (so chat is forbidden)."""
    async with world.sm() as s, s.begin():
        role = Role(organization_id=world.org, name="assistant_none")
        user = User(email=email, display_name=email.split("@")[0])
        s.add_all([role, user])
        await s.flush()
        s.add(OrganizationMembership(organization_id=world.org, user_id=user.id))
        s.add(UserRoleAssignment(organization_id=world.org, user_id=user.id, role_id=role.id))
    return hdr(email)


# --------------------------------------------------------------------------------- no model at all


async def test_without_a_key_the_answer_is_the_stored_facts(world: World) -> None:
    """No key configured: an honest deterministic digest, not an error and not a guess."""
    r = await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "deterministic" and body["grounded"] is True
    assert body["attachment"] is None
    assert body["trace"]["outcome"] == "not_configured" and body["trace"]["error"] is None
    assert body["trace"]["prompt_version"] == "assistant-chat-v1"
    assert body["trace"]["schema_version"] == "1"
    assert "not a model reply" in body["notice"]

    dashboard = (await world.client.get("/api/v1/dashboard", headers=hdr(MANAGER))).json()
    answer = body["answer"]
    assert answer.startswith("Stored records for ")
    assert f"{dashboard['total_requests']} procurement request(s)" in answer
    assert f"{dashboard['pending_approvals']} waiting approval" in answer
    assert f"{dashboard['products']} product(s) in the catalog" in answer

    # Nothing was spent: no model call, therefore no metered tokens.
    assert await count(world, AiUsageLog) == 0
    # Every citation names a page the user can open.
    assert body["sources"] and any(s["kind"] == "count" for s in body["sources"])
    assert all(s["href"] is None or s["href"].startswith("/") for s in body["sources"])


async def test_a_due_row_is_described_with_its_stored_date(world: World) -> None:
    inquiry = await due_inquiry(world, "RFQ-CHAT-DUE", days=1)
    body = (await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})).json()
    assert "RFQ-CHAT-DUE" in body["answer"] and "(due in 1 day)" in body["answer"]
    cited = next(
        s for s in body["sources"] if s["kind"] == "alert" and "RFQ-CHAT-DUE" in s["label"]
    )
    assert cited["href"] == f"/rfqs/{inquiry}"


async def test_the_answer_uses_the_same_window_the_board_shows(world: World) -> None:
    """A row due in 20 days is outside the default week and inside a widened window."""
    await due_inquiry(world, "RFQ-CHAT-LATER", days=20)
    default = (
        await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})
    ).json()
    assert "RFQ-CHAT-LATER" not in default["answer"]

    wide = await world.client.post(
        CHAT, params={"within_days": 30}, headers=hdr(MANAGER), json={"message": QUESTION}
    )
    assert wide.status_code == 200, wide.text
    assert "(due in 20 days)" in wide.json()["answer"]
    assert any(
        s["kind"] == "alert" and "RFQ-CHAT-LATER" in s["label"] for s in wide.json()["sources"]
    )

    for rejected in (0, 61):
        r = await world.client.post(
            CHAT, params={"within_days": rejected}, headers=hdr(MANAGER), json={"message": QUESTION}
        )
        assert r.status_code == 422, (rejected, r.text)


async def test_the_exchange_is_audited_without_storing_the_question(world: World) -> None:
    await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})
    rows = await audits(world, "assistant.chat")
    assert len(rows) == 1
    details = rows[0].details
    assert details["mode"] == "deterministic" and details["outcome"] == "not_configured"
    assert details["question_chars"] == len(QUESTION)  # a length, never the text
    assert details["attachment"] is None
    assert details["prompt_version"] == "assistant-chat-v1" and details["schema_version"] == "1"
    assert QUESTION not in json.dumps(details)
    async with world.sm() as s:
        actor = (await s.execute(select(User).where(User.email == MANAGER))).scalar_one()
    assert rows[0].actor_user_id == actor.id and rows[0].entity_type == "assistant"


# ----------------------------------------------------------------------------------- with a model


async def test_an_unusable_reply_is_discarded_and_its_tokens_are_still_logged(
    world: World, model: FakeModel
) -> None:
    """A reply that fails the schema is thrown away - it is never shown and never coerced."""
    # An extra field no version of the schema declares: the whole reply is refused, not trimmed.
    model.reply = {
        "answer": "Acme is cheapest at 0.99 EUR.",
        "grounded": True,
        "cited": ["ACME"],
        "confidence": 0.97,
    }
    r = await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "deterministic" and body["trace"]["outcome"] == "rejected"
    assert "did not match the answer schema" in body["notice"]
    assert "0.99" not in body["answer"]  # the invented figure never reaches the user
    assert body["answer"].startswith("Stored records for ")
    assert len(model.calls) == 1

    async with world.sm() as s:
        usage = list((await s.execute(select(AiUsageLog))).scalars())
    assert len(usage) == 1  # the tokens were spent upstream, so they are recorded
    row = usage[0]
    assert (row.operation, row.provider, row.model, row.key_source) == (
        "assistant.chat",
        "openai-compatible",
        MODEL,
        "platform",
    )
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (120, 30, 150)
    details = (await audits(world, "assistant.chat"))[0].details
    assert details["mode"] == "deterministic" and details["outcome"] == "rejected"


async def test_a_grounded_answer_is_returned_with_the_facts_that_produced_it(
    world: World, model: FakeModel
) -> None:
    await due_inquiry(world, "RFQ-CHAT-DUE", days=2)
    await due_inquiry(world, "OTHER-CHAT-DUE", org=world.other_org, days=2)
    model.reply = {
        "answer": "RFQ-CHAT-DUE is due in 2 days.",
        "grounded": True,
        "cited": ["RFQ-CHAT-DUE"],
    }
    r = await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "RFQ-CHAT-DUE is due in 2 days."  # the model's words, as written
    assert body["mode"] == "ai" and body["grounded"] is True and body["notice"] is None
    assert body["trace"]["outcome"] == "accepted" and body["trace"]["model"] == MODEL

    sent = model.calls[0]
    assert sent["question"] == QUESTION
    assert len(sent["prompt"]) < MAX_PROMPT_CHARS + 600  # the template around a bounded context
    context = sent["context"]
    assert context["organization"] == "Northwind Industrial Supply (DEMO)"
    assert context["today"] == utcnow().date().isoformat()
    assert context["alert_window_days"] == 7
    dashboard = (await world.client.get("/api/v1/dashboard", headers=hdr(MANAGER))).json()
    assert context["counts"] == {
        "procurement_requests": dashboard["total_requests"],
        "requests_awaiting_review": dashboard["awaiting_review"],
        "approvals_pending": dashboard["pending_approvals"],
        "supplier_candidates": dashboard["supplier_candidates"],
        "products_in_catalog": dashboard["products"],
    }
    # Only this tenant's rows are ever in the context, with their stored dates.
    references = {item["reference"] for item in context["alerts"]["items"]}
    assert "RFQ-CHAT-DUE" in references and "OTHER-CHAT-DUE" not in references
    assert "OTHER-CHAT-DUE" not in sent["prompt"]
    cited = next(i for i in context["alerts"]["items"] if i["reference"] == "RFQ-CHAT-DUE")
    assert cited["due_on"] == (utcnow().date() + timedelta(days=2)).isoformat()
    assert cited["severity"] == "warning" and cited["days_remaining"] == 2
    assert len({item["id"] for item in context["alerts"]["items"]}) == len(
        context["alerts"]["items"]
    )

    details = (await audits(world, "assistant.chat"))[0].details
    assert details["mode"] == "ai" and details["outcome"] == "accepted"
    assert details["model"] == MODEL and details["sources"] == len(body["sources"])


async def test_a_model_refusal_is_shown_as_the_answer_not_replaced(
    world: World, model: FakeModel
) -> None:
    """A refusal is a correct answer: it is shown as written, with its notice."""
    model.reply = {
        "answer": "The stored records do not contain next quarter's profit.",
        "grounded": False,
        "cited": [],
    }
    body = (await world.client.post(CHAT, headers=hdr(MANAGER), json={"message": QUESTION})).json()
    assert body["mode"] == "ai" and body["grounded"] is False
    assert body["answer"].startswith("The stored records do not contain")
    assert "do not answer this question" in body["notice"]
    assert body["trace"]["outcome"] == "accepted"  # a refusal is a valid, honest answer


async def test_chat_is_scoped_to_the_callers_tenant_and_permissions(
    world: World, model: FakeModel
) -> None:
    model.reply = {"answer": "Nothing is due.", "grounded": True, "cited": []}
    r = await world.client.post(CHAT, headers=hdr(OTHER_ADMIN), json={"message": QUESTION})
    assert r.status_code == 200, r.text
    sent = model.calls[0]
    assert sent["context"]["organization"] == "Other Corp"
    assert sent["context"]["counts"]["procurement_requests"] == 0
    assert "Northwind" not in sent["prompt"] and "Hex bolt" not in sent["prompt"]
    assert all(s["label"].startswith("0 ") for s in r.json()["sources"])  # nothing else leaks in

    assert (await world.client.post(CHAT, json={"message": QUESTION})).status_code == 401
    await permissionless_member(world, "assistant.nobody@demo.example")
    denied = await world.client.post(
        CHAT, headers=hdr("assistant.nobody@demo.example"), json={"message": QUESTION}
    )
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "FORBIDDEN"

    # A blank or oversized question is refused before any token is spent.
    for payload in ({"message": ""}, {"message": "   "}, {"message": "x" * 2001}, {}):
        assert (
            await world.client.post(CHAT, headers=hdr(MANAGER), json=payload)
        ).status_code == 422
    assert len(model.calls) == 1  # only the tenant question above reached the model


# --------------------------------------------------------------- attaching a file to the question


async def test_attaching_a_file_reads_it_and_imports_nothing(world: World) -> None:
    """The `+` upload: the same detection pipeline, a preview, and no business row at all."""
    padded = "  What   is in this   file?  "
    before = (await count(world, SourceDocument), await count(world, ImportJob))
    r = await world.client.post(
        CHAT_FILE,
        headers=hdr(MANAGER),
        files={"file": ("quotes.csv", QUOTATION_CSV, "text/csv")},
        data={"message": padded, "within_days": "14"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    attachment = body["attachment"]
    assert attachment["filename"] == "quotes.csv"
    assert attachment["sha256"] == hashlib.sha256(QUOTATION_CSV).hexdigest()
    assert attachment["doc_type"] == "supplier_quotation" and attachment["method"] == "rules"
    assert attachment["line_count"] == 2 and attachment["href"] == "/upload"
    assert attachment["currency"] == "EUR" and attachment["estimated_total"] == "135.00"
    assert attachment["reasons"]
    # The answer says what the file is, and that nothing was committed.
    assert "Attached file quotes.csv was read as supplier_quotation" in body["answer"]
    assert "Nothing has been imported yet." in body["answer"]
    assert {"kind": "attachment", "label": "quotes.csv", "href": "/upload"} in body["sources"]
    assert (await count(world, SourceDocument), await count(world, ImportJob)) == before

    details = (await audits(world, "assistant.chat"))[0].details
    assert details["question_chars"] == len("What is in this file?")  # normalized, not padded
    assert details["attachment"] == "quotes.csv" and details["mode"] == "deterministic"
    assert len(await audits(world, "import.detected")) == 1  # the reading itself is audited


async def test_the_attached_upload_is_validated_like_every_other_upload(world: World) -> None:
    upload = {"file": ("quotes.csv", QUOTATION_CSV, "text/csv")}

    # No question at all: the documented default is asked, and the audit records its length.
    r = await world.client.post(CHAT_FILE, headers=hdr(MANAGER), files=upload)
    assert r.status_code == 200, r.text
    details = (await audits(world, "assistant.chat"))[0].details
    assert details["question_chars"] == len(DEFAULT_ATTACHMENT_QUESTION)

    # The window is bounded, the file is required, and the extension allowlist still applies.
    too_narrow = await world.client.post(
        CHAT_FILE, headers=hdr(MANAGER), files=upload, data={"within_days": "0"}
    )
    assert too_narrow.status_code == 422
    too_wide = await world.client.post(
        CHAT_FILE, headers=hdr(MANAGER), files=upload, data={"within_days": "61"}
    )
    assert too_wide.status_code == 422
    missing = await world.client.post(CHAT_FILE, headers=hdr(MANAGER), data={"message": QUESTION})
    assert missing.status_code == 422
    rejected = await world.client.post(
        CHAT_FILE,
        headers=hdr(MANAGER),
        files={"file": ("evil.exe", b"MZ\x00binary", "application/octet-stream")},
    )
    assert rejected.status_code == 415
    assert rejected.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"
    assert "evil.exe" not in rejected.text  # the message names the suffix only, never the path

    # Attaching a document needs the import permission, not only the chat permission.
    await permissionless_member(world, "assistant.nofiles@demo.example")
    stored = (await count(world, SourceDocument), await count(world, ImportJob))
    denied = await world.client.post(
        CHAT_FILE, headers=hdr("assistant.nofiles@demo.example"), files=upload
    )
    assert denied.status_code == 403
    # The refused request stored no file and created no job of any kind.
    assert (await count(world, SourceDocument), await count(world, ImportJob)) == stored
