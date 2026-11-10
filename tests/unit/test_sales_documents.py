"""Customer-quotation document rendering (PDF and DOCX) from the canonical template payload."""

import io
import zipfile
from datetime import date
from decimal import Decimal
from typing import Any

from procurement.models import Customer, CustomerQuote, CustomerQuoteRevision, SalesRequest
from procurement.services.sales.documents import (
    QUOTE_DOCUMENT_MEDIA_TYPES,
    _shape,
    build_quote_document,
    render_quote,
    render_quote_docx,
    render_quote_pdf,
)


def _canonical_document() -> dict[str, Any]:
    return {
        "document": "customer_quotation",
        "schema_version": 1,
        "organization": "Northwind Trading",
        "reference": "Q-1001",
        "request_reference": "SR-2026-0001",
        "customer": {
            "name": "Acme Trading",
            "contact_name": "Ada Lovelace",
            "email": "a@acme.test",
            "phone": None,
            "country_code": "DE",
        },
        "currency": "EUR",
        "total_amount": "46.0000",
        "quoted_on": "2026-11-10",
        "valid_until": "2099-12-31",
        "lines": [
            {
                "line_number": "1",
                "description": "Widget A",
                "quantity": "10",
                "unit": "pcs",
                "unit_price": "2.5",
                "line_total": "25.0000",
            },
            {
                "line_number": "2",
                "description": "Widget B",
                "quantity": "3",
                "unit": "pcs",
                "unit_price": "7",
                "line_total": "21.0000",
            },
        ],
        "terms": "Net 30 days",
        "notes": "Delivery in two batches",
    }


def test_build_quote_document_reads_the_immutable_revision() -> None:
    revision = CustomerQuoteRevision(
        payload={
            "lines": [
                {
                    "line_number": "1",
                    "description": "Widget A",
                    "quantity": "10",
                    "unit": "pcs",
                    "unit_price": "2.5",
                    "line_total": "25.0000",
                }
            ],
            "terms": "Net 30",
            "notes": None,
        },
        currency="EUR",
        total_amount=Decimal("25.0000"),
        quoted_on=date(2026, 11, 10),
        valid_until=date(2099, 12, 31),
    )
    document = build_quote_document(
        organization_name="Northwind Trading",
        request=SalesRequest(reference="SR-2026-0001"),
        customer=Customer(
            name="Acme Trading",
            contact_name="Ada Lovelace",
            email="a@acme.test",
            phone=None,
            country_code="DE",
        ),
        quote=CustomerQuote(reference="Q-1001"),
        revision=revision,
    )
    assert document["document"] == "customer_quotation" and document["schema_version"] == 1
    assert document["reference"] == "Q-1001"
    assert document["request_reference"] == "SR-2026-0001"
    assert document["customer"]["name"] == "Acme Trading"
    assert document["currency"] == "EUR" and document["total_amount"] == "25.0000"
    assert document["quoted_on"] == "2026-11-10"
    assert document["lines"][0]["description"] == "Widget A"
    assert document["terms"] == "Net 30"


def test_render_quote_docx_is_a_valid_word_archive() -> None:
    document = _canonical_document()
    content = render_quote_docx(document)
    assert content.startswith(b"PK")  # OOXML files are zip archives

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert "word/document.xml" in archive.namelist()
        xml = archive.read("word/document.xml").decode("utf-8")

    # The Word body must carry the same information as the PDF.
    assert "Q-1001" in xml
    assert "Northwind Trading" in xml
    assert "Acme Trading" in xml
    assert "Widget A" in xml and "Widget B" in xml
    assert "46.0000" in xml
    assert "Net 30 days" in xml and "Delivery in two batches" in xml


def test_render_quote_docx_builds_the_expected_table() -> None:
    from docx import Document  # lazy, exactly like the renderer

    document = _canonical_document()
    word = Document(io.BytesIO(render_quote_docx(document)))
    assert len(word.tables) == 1
    table = word.tables[0]
    assert len(table.columns) == 6
    assert len(table.rows) == 4  # header + two lines + total
    assert [cell.text for cell in table.rows[0].cells] == [
        "#",
        "Description",
        "Qty",
        "Unit",
        "Unit price",
        "Total",
    ]
    assert table.rows[1].cells[1].text == "Widget A"
    assert table.rows[-1].cells[-1].text == "46.0000"


def test_render_quote_dispatches_on_format_and_reports_media_types() -> None:
    document = _canonical_document()
    assert render_quote(document, "docx").startswith(b"PK")
    assert render_quote(document).startswith(b"%PDF")  # default is pdf
    assert render_quote_pdf(document).startswith(b"%PDF")
    assert QUOTE_DOCUMENT_MEDIA_TYPES == {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }


def _persian_document() -> dict[str, Any]:
    document = _canonical_document()
    document["customer"] = {
        "name": "شرکت صنایع آرس",
        "contact_name": "نگار احمدی",
        "email": "negar@ares.example",
        "phone": None,
        "country_code": "IR",
    }
    document["lines"][0]["description"] = "کیت آب‌بندی هیدرولیک"
    document["lines"][0]["unit"] = "عدد"
    document["terms"] = "پرداخت ۳۰ روزه"
    document["notes"] = "ارسال در دو مرحله"
    return document


def test_shape_joins_arabic_script_and_leaves_latin_alone() -> None:
    assert _shape("Widget A") == "Widget A"
    shaped = _shape("سلام")
    assert shaped != "سلام"
    # arabic_reshaper emits the Arabic Presentation Forms blocks, which reportlab can draw.
    assert all(0xFB50 <= ord(char) <= 0xFEFF for char in shaped)


def test_persian_quotation_pdf_embeds_the_bundled_font() -> None:
    content = render_quote_pdf(_persian_document())
    assert content.startswith(b"%PDF")
    # The bundled TTF is registered (not the Helvetica fallback), so Persian glyphs are drawable.
    assert b"Vazirmatn" in content
    assert len(content) > 2000


def test_persian_quotation_docx_marks_text_right_to_left() -> None:
    content = render_quote_docx(_persian_document())
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    # Word keeps the logical text and uses the direction flags; no shaping is applied.
    assert "نگار احمدی" in xml
    assert "کیت آب‌بندی هیدرولیک" in xml
    assert "<w:bidi" in xml
    assert "<w:rtl" in xml
