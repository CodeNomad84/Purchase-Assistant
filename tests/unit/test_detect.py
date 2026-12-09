"""Unit tests for the smart detector: classification, header reading, and the model boundary.

No database is involved. The only external service is the chat model, which is replaced at the
adapter seam (``detect._ai_read``) by a contract-compliant fake; everything else - parsing,
header detection, line building, totals - runs for real on generated fixtures (CLAUDE.md §8).
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from procurement.core.config import Settings
from procurement.legacy.models import FileKind, ParseOptions
from procurement.schemas.imports import DetectedLine
from procurement.services.imports import detect
from tests.fixtures.builders import (
    make_docx,
    make_scanned_pdf,
    make_xls,
    make_xlsx,
    make_xlsx_with_preamble,
)

DB_URL = "postgresql+asyncpg://user:pass@localhost:5432/tradeflow"
SHA = "c" * 64


def settings(**overrides: Any) -> Settings:
    """A settings object with the model off, unless a test turns it on explicitly."""
    base: dict[str, Any] = {
        "database_url": DB_URL,
        "ai_enabled": True,
        "ai_api_key": None,
        "ai_vision_model": "",
    }
    return Settings(_env_file=None, **{**base, **overrides})


def upload(path: Path, kind: FileKind, **kw: Any) -> detect.DetectionInput:
    return detect.DetectionInput(
        filename=path.name,
        kind=kind,
        sha256=SHA,
        size_bytes=path.stat().st_size,
        options=ParseOptions(),
        path=path,
        **kw,
    )


def sample_line(**overrides: Any) -> DetectedLine:
    values: dict[str, Any] = {
        "line": 1,
        "table": "Lines",
        "row": 2,
        "name": None,
        "product_code": None,
        "description": "Bolt",
        "manufacturer": None,
        "unit": "pcs",
        "quantity": None,
        "unit_price": None,
        "currency": None,
        "lead_time_days": None,
        "quoted_on": None,
        "fields_detected": ["description"],
        "confidence": 1.0,
    }
    return DetectedLine(**{**values, **overrides})


def _fake_reading(**overrides: Any) -> detect.AiReading:
    values: dict[str, Any] = {
        "doc_type": "customer_request",
        "confidence": 0.82,
        "title": None,
        "document_number": None,
        "document_date": None,
        "supplier_name": None,
        "customer_name": None,
        "currency": None,
        "evidence": ["bitte Angebot abgeben"],
    }
    return detect.AiReading(**{**values, **overrides})


# ------------------------------------------------------------------ deterministic classification


@pytest.mark.parametrize(
    ("headers", "text", "expected"),
    [
        (["Description", "Qty"], "Request for quotation RFQ-1", "customer_request"),
        (["Description"], "price list 2026", "product_catalog"),
        (["Description", "Unit Price", "Currency"], "", "supplier_quotation"),
    ],
)
def test_classification_uses_headers_and_preamble(
    headers: list[str], text: str, expected: str
) -> None:
    doc_type, confidence, reasons = detect.classify_columns(headers, text)
    assert doc_type == expected
    assert 0.0 < confidence <= 0.95
    assert reasons  # a verdict is always explained


def test_unrecognised_document_stays_unknown_instead_of_guessing() -> None:
    doc_type, confidence, reasons = detect.classify_columns(["Notes"], "hello world")
    assert doc_type == "unknown"
    assert confidence == 0.1
    assert "no known column headers" in reasons


# ------------------------------------------------------------------ metadata from printed labels


def test_metadata_needs_an_explicit_label_and_never_invents_one() -> None:
    text = "Quotation No: Q-7001\nSupplier: Acme GmbH\nDate: 2026-03-01\nbare 4711 line"
    meta = detect.read_metadata(text, rows=[])
    assert meta["document_number"] == "Q-7001"
    assert meta["supplier_name"] == "Acme GmbH"
    assert meta["document_date"] == "2026-03-01"
    assert meta["title"] == "bare 4711 line"  # a title, never a number or a party
    assert meta["customer_name"] is None


def test_currency_falls_back_from_column_to_printed_token() -> None:
    assert detect.read_metadata("", rows=[{"currency": "eur"}])["currency"] == "EUR"
    assert detect.read_metadata("Prices in تومان per unit", rows=[])["currency"] == "IRT"


def test_sample_location_prefixes_do_not_hide_printed_labels() -> None:
    """Parsers prefix sample rows with their own location marker; the label still has to be read."""
    meta = detect.read_metadata("[Lines r2] Supplier: Acme GmbH", rows=[])
    assert meta["supplier_name"] == "Acme GmbH"


def test_title_is_prose_above_the_table_and_never_a_row() -> None:
    # A CSV sample starts with its header row: column names are structure, so no title is invented.
    csv_sample = "Name,Product Code,Unit Price,Currency\nHex bolt,FX-HB-1,0.45,EUR"
    assert detect.read_metadata(csv_sample, rows=[])["title"] is None
    spreadsheet = (
        "[Lines r1] Price list 2026\n"
        "[Lines r2] Supplier: Acme GmbH\n"
        "[Lines r3] Inquiry Ref | Line | Description\n"
        "[Lines r4] RFQ-1 | 1 | Bolt"
    )
    meta = detect.read_metadata(spreadsheet, rows=[])
    assert meta["title"] == "Price list 2026"
    assert meta["supplier_name"] == "Acme GmbH"
    # One comma is still prose (a contact line), not a rendered table row.
    docx = "Quotation Q-7001\nContact: sales@acme.example, +49 30 1234"
    assert detect.read_metadata(docx, rows=[])["title"] == "Quotation Q-7001"


# ------------------------------------------------------------------ totals


def test_preview_total_refuses_mixed_currencies() -> None:
    same = [
        sample_line(unit_price="10.00", quantity="2", currency="EUR"),
        sample_line(line=2, row=3, unit_price="5.50", currency="EUR"),
    ]
    assert detect.estimate_total(same) == "25.50"
    mixed = [same[0], sample_line(line=2, row=3, unit_price="5.50", currency="USD")]
    assert detect.estimate_total(mixed) is None
    assert detect.estimate_total([sample_line(quantity="2")]) is None  # nothing priced


# ------------------------------------------------------------------ rules-only reading


async def test_rules_reading_reports_counts_without_claiming_ai(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "lines.xlsx")
    out = await detect.detect_document(upload(path, FileKind.XLSX), settings())

    assert out.method == "rules"
    assert out.ai is None  # no model was configured, so none is claimed
    assert out.parser_name == "legacy-xlsx"
    assert out.header_row == 1
    assert out.counts == {
        "lines": 3,
        "with_price": 3,
        "with_quantity": 3,
        "with_code": 0,
        "needs_review": 0,
    }
    assert out.estimated_total == "279.00"
    assert out.lines[0].unit_price == "0.12"  # the document's own text, unconverted
    assert out.mapping["description"] == "Description"
    assert out.sha256 == SHA
    assert out.size_bytes == path.stat().st_size


async def test_legacy_xls_upload_is_read_the_same_way(tmp_path: Path) -> None:
    path = make_xls(tmp_path / "lines.xls")
    out = await detect.detect_document(upload(path, FileKind.XLS), settings())
    assert out.parser_name == "legacy-xls"
    assert out.counts["lines"] == 3
    assert out.lines[0].description == "Hex bolt M8x40"


async def test_preamble_rows_are_skipped_and_reported(tmp_path: Path) -> None:
    path = make_xlsx_with_preamble(
        tmp_path / "p.xlsx",
        [["Price list 2026"], ["Supplier: Acme GmbH"]],
        [["RFQ-1", 1, "Bolt", 10, "pcs", 1.5, "EUR"]],
    )
    out = await detect.detect_document(upload(path, FileKind.XLSX), settings())
    assert out.header_row == 3
    assert out.preamble_rows_skipped == 2
    assert out.columns[:2] == ["Inquiry Ref", "Line"]  # the title row never became the header
    assert out.metadata.supplier_name == "Acme GmbH"
    assert any("above the header" in reason for reason in out.reasons)


async def test_docx_upload_reads_tables_and_letterhead(tmp_path: Path) -> None:
    path = make_docx(tmp_path / "quote.docx")
    out = await detect.detect_document(upload(path, FileKind.DOCX), settings())
    assert out.parser_name == "legacy-docx"
    assert out.counts["lines"] == 2
    assert out.doc_type == "supplier_quotation"
    assert out.metadata.document_number == "Q-7001"
    assert out.metadata.supplier_name == "Acme GmbH"
    assert out.metadata.source == "document"

# ------------------------------------------------------------------ the model boundary


async def test_model_answer_sets_type_and_labels_but_never_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_xlsx(tmp_path / "lines.xlsx")
    rules = await detect.detect_document(upload(path, FileKind.XLSX), settings())

    async def fake_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        return _fake_reading(document_number="REQ-77", customer_name="Beta Metals")

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    out = await detect.detect_document(upload(path, FileKind.XLSX), settings(ai_api_key="k"))

    assert out.method == "ai"
    assert out.doc_type == "customer_request"
    assert out.ai is not None
    assert out.ai.outcome == "accepted"
    assert out.ai.prompt_version == detect.PROMPT_VERSION
    assert out.ai.schema_version == detect.SCHEMA_VERSION
    assert out.ai.model == "gpt-4o-mini"
    # line items and counts always come from the parsed file, never from the model
    assert out.lines == rules.lines
    assert out.counts == rules.counts
    # the model filled labels the document did not print, and the source says so
    assert out.metadata.document_number == "REQ-77"
    assert out.metadata.customer_name == "Beta Metals"
    assert out.metadata.source == "merged"
    assert any(reason.startswith("model evidence:") for reason in out.reasons)


async def test_printed_label_outranks_a_contradicting_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_docx(tmp_path / "quote.docx")

    async def fake_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        return _fake_reading(
            doc_type="supplier_quotation",
            confidence=0.99,
            document_number="XX-1",
            supplier_name="Made Up Trading LLC",
        )

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    out = await detect.detect_document(upload(path, FileKind.DOCX), settings(ai_api_key="k"))

    assert out.metadata.document_number == "Q-7001"  # printed in the document
    assert out.metadata.supplier_name == "Acme GmbH"
    assert out.metadata.source == "document"  # the model contributed nothing new


async def test_unusable_model_answer_falls_back_and_is_traced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_xlsx(tmp_path / "lines.xlsx")
    rules = await detect.detect_document(upload(path, FileKind.XLSX), settings())

    async def failing_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        raise detect.AiUnavailable("HTTP 429")

    monkeypatch.setattr(detect, "_ai_read", failing_ai_read)
    out = await detect.detect_document(upload(path, FileKind.XLSX), settings(ai_api_key="k"))

    assert out.method == "rules"  # honest: the model did not answer
    assert out.ai is not None
    assert out.ai.outcome == "unavailable"
    assert out.ai.error is not None
    assert "429" in out.ai.error
    assert out.doc_type == rules.doc_type
    assert out.lines == rules.lines


async def test_image_without_a_vision_model_is_never_sent_anywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exploding_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        raise AssertionError("no model call may happen without a vision model")

    monkeypatch.setattr(detect, "_ai_read", exploding_ai_read)
    data = detect.DetectionInput(
        filename="scan.png",
        kind=FileKind.IMAGE,
        sha256=SHA,
        size_bytes=12,
        options=ParseOptions(),
        image=b"\x89PNG\r\n\x1a\nfake",
    )
    out = await detect.detect_document(data, settings())

    assert out.method == "rules"
    assert out.lines == []
    assert out.counts["lines"] == 0
    assert [issue.code for issue in out.issues] == ["IMAGE_REQUIRES_VISION"]
    assert out.ai is not None
    assert out.ai.outcome == "not_configured"


async def test_image_with_a_vision_model_is_read_through_the_vision_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    async def fake_ai_read(
        _settings: Settings,
        _runtime: Any,
        *,
        kind: FileKind,
        text: str,
        images: Sequence[bytes] = (),
        **kw: Any,
    ) -> detect.AiReading:
        seen.update(kind=kind, images=tuple(images), text=text)
        return _fake_reading(doc_type="supplier_quotation", confidence=0.7, currency="EUR")

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    data = detect.DetectionInput(
        filename="scan.png",
        kind=FileKind.IMAGE,
        sha256=SHA,
        size_bytes=12,
        options=ParseOptions(),
        image=b"\x89PNG\r\n\x1a\nfake",
    )
    out = await detect.detect_document(data, settings(ai_api_key="k", ai_vision_model="gpt-4o"))

    assert seen["kind"] is FileKind.IMAGE
    assert list(seen["images"]) == [b"\x89PNG\r\n\x1a\nfake"]
    assert out.method == "ai"
    assert out.ai is not None
    assert out.ai.model == "gpt-4o"
    assert out.doc_type == "supplier_quotation"
    assert out.lines == []  # the model answered without items: nothing is invented


async def test_scanned_pdf_is_rendered_and_read_by_the_vision_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_scanned_pdf(tmp_path / "scan.pdf")
    seen: dict[str, Any] = {}

    async def fake_ai_read(
        _settings: Settings,
        _runtime: Any,
        *,
        kind: FileKind,
        text: str,
        images: Sequence[bytes] = (),
        **kw: Any,
    ) -> detect.AiReading:
        seen.update(kind=kind, images=tuple(images), text=text)
        return _fake_reading(
            doc_type="supplier_quotation",
            confidence=0.8,
            supplier_name="Acme GmbH",
            items=[
                detect.AiItem(
                    row_no="1",
                    product_name="Hex bolt M8x40",
                    quantity="2",
                    unit="pcs",
                    unit_price="10.00",
                    total_price="20.00",
                    currency="EUR",
                )
            ],
        )

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    out = await detect.detect_document(
        upload(path, FileKind.PDF), settings(ai_api_key="k", ai_vision_model="gpt-4o")
    )

    assert seen["kind"] is FileKind.PDF
    assert seen["images"], "the page has to be drawn, there is no text to send"
    assert seen["images"][0].startswith(b"\xff\xd8\xff")  # JPEG, not the raw PDF
    assert out.method == "ai"
    assert out.ai is not None and out.ai.model == "gpt-4o"
    assert out.counts["lines"] == 1
    assert out.lines[0].name == "Hex bolt M8x40"
    assert out.lines[0].total_price == "20.0000"
    assert out.metadata.supplier_name == "Acme GmbH"
    # The reading is described honestly: the OCR error is replaced by what actually happened.
    codes = [issue.code for issue in out.issues]
    assert "OCR_REQUIRED" not in codes
    assert "SCANNED_PDF_READ_BY_VISION" in codes


async def test_scanned_pdf_without_a_vision_model_is_not_sent_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_scanned_pdf(tmp_path / "scan.pdf")

    async def exploding_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        raise AssertionError("a scan may not be sent without a vision model")

    monkeypatch.setattr(detect, "_ai_read", exploding_ai_read)
    out = await detect.detect_document(upload(path, FileKind.PDF), settings(ai_api_key="k"))

    assert out.method == "rules"
    assert out.lines == []
    assert "OCR_REQUIRED" in [issue.code for issue in out.issues]
    assert out.ai is not None and out.ai.outcome == "not_configured"


def test_rendering_a_scanned_pdf_produces_page_images(tmp_path: Path) -> None:
    pages = detect.render_pdf_pages(make_scanned_pdf(tmp_path / "scan.pdf"))
    assert len(pages) == 1
    assert pages[0].startswith(b"\xff\xd8\xff")
    assert detect.render_pdf_pages(None) == []
    assert detect.render_pdf_pages(tmp_path / "missing.pdf", limit=2) == []


async def test_model_items_are_recomputed_and_flagged_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transcribed row is a reading, not a fact: quantity x price wins over the printed total."""

    async def fake_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        return _fake_reading(
            doc_type="supplier_quotation",
            confidence=0.6,
            items=[
                detect.AiItem(
                    product_name="Hex bolt M8x40",
                    quantity="2",
                    unit_price="10.00",
                    total_price="30.00",  # wrong on purpose
                    currency="EUR",
                ),
                detect.AiItem(product_name="Washer M8", unit="pcs"),
                detect.AiItem(product_name="", technical_spec=""),
            ],
        )

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    data = detect.DetectionInput(
        filename="scan.png",
        kind=FileKind.IMAGE,
        sha256=SHA,
        size_bytes=12,
        options=ParseOptions(),
        image=b"\x89PNG\r\n\x1a\nfake",
    )
    out = await detect.detect_document(data, settings(ai_api_key="k", ai_vision_model="gpt-4o"))

    assert [line.name for line in out.lines] == ["Hex bolt M8x40", "Washer M8"]  # no empty row
    first, second = out.lines
    assert first.total_price == "20.0000"  # recomputed, not the printed 30.00
    assert first.needs_review is True
    assert second.needs_review is True  # no price, no quantity, no currency
    assert out.counts["needs_review"] == 2
    codes = [issue.code for issue in out.issues]
    assert "AI_ITEM_TOTAL_MISMATCH" in codes
    assert "AI_ITEM_INCOMPLETE" in codes


async def test_model_items_never_override_a_table_that_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_xlsx(tmp_path / "lines.xlsx")
    rules = await detect.detect_document(upload(path, FileKind.XLSX), settings())

    async def fake_ai_read(*args: Any, **kwargs: Any) -> detect.AiReading:
        return _fake_reading(items=[detect.AiItem(product_name="Invented item", quantity="1")])

    monkeypatch.setattr(detect, "_ai_read", fake_ai_read)
    out = await detect.detect_document(upload(path, FileKind.XLSX), settings(ai_api_key="k"))

    assert out.lines == rules.lines
    assert any("were not used" in reason for reason in out.reasons)


def test_an_item_with_an_unknown_key_is_rejected() -> None:
    with pytest.raises(ValueError):
        detect.AiItem(product_name="Bolt", discount="10%")  # type: ignore[call-arg]


def test_item_numbers_are_read_as_printed_text() -> None:
    item = detect.AiItem.model_validate(
        {"product_name": "Bolt", "quantity": 12, "unit_price": 0.125, "row_no": 3}
    )
    assert item.quantity == "12"
    assert item.unit_price == "0.125"  # never rounded or converted
    assert item.row_no == "3"


def test_the_prompt_renders_and_says_what_is_attached() -> None:
    """The template is only ever filled in the real adapter: a stray brace must fail here."""
    prompt = detect._USER_TEMPLATE.format(
        kind="pdf", text="(none)", attached=detect._attached_note(2), max_items=detect.MAX_LINES
    )
    assert "2 page images are attached" in prompt
    assert "total_price" in prompt and "items" in prompt
    assert "No page images are attached" in detect._attached_note(0)
    assert "One page image" in detect._attached_note(1)


def test_model_answer_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError):
        detect.AiReading(  # type: ignore[call-arg]
            doc_type="supplier_quotation", confidence=0.5, unexpected="x"
        )


def test_error_text_is_short_and_not_the_request() -> None:
    described = detect._describe(RuntimeError("connect to https://api.example/v1 failed"))
    assert described.startswith("RuntimeError:")
    assert len(described) <= 200


def test_alias_table_is_the_single_header_vocabulary() -> None:
    """The detector must not carry its own header words: it uses the repository alias table."""
    fields, _ = detect.mp.auto_map(["Target Price", "Qty", "Supplier"])
    assert fields["unit_price"] == "Target Price"
    assert fields["quantity"] == "Qty"
