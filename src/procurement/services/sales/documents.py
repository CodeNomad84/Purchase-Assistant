"""Render a customer quotation to a fixed-format PDF or Word file from its canonical payload.

The template payload (``build_quote_document``) is the single source of truth for the company's
"specific format" - the repetitive file they regenerate by hand today. The format-specific
renderers (``render_quote_pdf`` via reportlab, ``render_quote_docx`` via python-docx) turn that
payload into a document, so the data model never changes when a new format is added.
"""

import io
import re
from datetime import date
from typing import Any, Final, Literal
from xml.sax.saxutils import escape

from procurement.models import Customer, CustomerQuote, CustomerQuoteRevision, SalesRequest

# The formats the API may hand back; the string is also the file extension.
QuoteDocumentFormat = Literal["pdf", "docx"]

# Arabic-script characters (Persian, Arabic, Urdu, ...). Used to decide whether a string needs
# shaping before it reaches reportlab.
_ARABIC_SCRIPT: Final = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)

# The bundled font (SIL OFL 1.1, see assets/fonts/OFL.txt) covers Latin and Arabic scripts, so a
# quotation with a Persian customer name keeps its glyphs instead of rendering as empty boxes.
_PDF_FONTS: Final[dict[str, str]] = {
    "QuoteSans": "Vazirmatn-Regular.ttf",
    "QuoteSans-Bold": "Vazirmatn-Bold.ttf",
}
_FALLBACK_FONTS: Final[tuple[str, str]] = ("Helvetica", "Helvetica-Bold")

# Word needs an explicit direction flag on the paragraph (``w:bidi``) and on each run (``w:rtl``)
# for right-to-left scripts; python-docx exposes no API for either, so they are inserted by hand.
# The tuples list the OOXML siblings that must follow the inserted element, keeping the document
# schema-valid (Word is stricter here than a lenient reader would be).
_DOCX_PPR_AFTER_BIDI: Final = (
    "w:adjustRightInd",
    "w:snapToGrid",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:mirrorIndents",
    "w:suppressOverlap",
    "w:jc",
    "w:textDirection",
    "w:textAlignment",
    "w:textboxTightWrap",
    "w:outlineLvl",
    "w:divId",
    "w:cnfStyle",
    "w:rPr",
    "w:sectPr",
)
_DOCX_RPR_AFTER_RTL: Final = ("w:cs", "w:em", "w:lang", "w:eastAsianLayout", "w:specVanish")

QUOTE_DOCUMENT_MEDIA_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def build_quote_document(
    *,
    organization_name: str,
    request: SalesRequest,
    customer: Customer,
    quote: CustomerQuote,
    revision: CustomerQuoteRevision,
) -> dict[str, Any]:
    """Canonical template data (versioned). Never mixed with other currencies or customers."""
    payload = revision.payload if isinstance(revision.payload, dict) else {}
    lines = payload.get("lines", []) if isinstance(payload.get("lines"), list) else []
    return {
        "document": "customer_quotation",
        "schema_version": 1,
        "organization": organization_name,
        "reference": quote.reference or request.reference,
        "request_reference": request.reference,
        "customer": {
            "name": customer.name,
            "contact_name": customer.contact_name,
            "email": customer.email,
            "phone": customer.phone,
            "country_code": customer.country_code,
        },
        "currency": revision.currency,
        "total_amount": str(revision.total_amount),
        "quoted_on": _iso(revision.quoted_on),
        "valid_until": _iso(revision.valid_until),
        "lines": lines,
        "terms": payload.get("terms"),
        "notes": payload.get("notes"),
    }


def _quote_font_family() -> tuple[str, str]:
    """Register the bundled font and return (regular, bold) names.

    Falls back to the built-in Helvetica pair when the font assets are unavailable (for example a
    stripped deployment); Latin quotations still render, Arabic-script ones would then need the
    assets restored.
    """
    from importlib.resources import as_file, files

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    try:
        font_dir = files("procurement").joinpath("assets/fonts")
        registered = set(pdfmetrics.getRegisteredFontNames())
        for name, filename in _PDF_FONTS.items():
            if name in registered:
                continue
            with as_file(font_dir.joinpath(filename)) as path:
                pdfmetrics.registerFont(TTFont(name, str(path)))
    except Exception:  # a missing or unreadable font must never break the export
        return _FALLBACK_FONTS
    return "QuoteSans", "QuoteSans-Bold"


def _shape(text: str) -> str:
    """Return ``text`` shaped for reportlab, which does neither contextual shaping nor bidi.

    Latin-only strings are returned untouched; anything containing Arabic-script characters is
    reshaped (joining forms) and reordered (right-to-left runs) first.
    """
    if not _ARABIC_SCRIPT.search(text):
        return text
    import arabic_reshaper
    from bidi.algorithm import get_display

    return str(get_display(arabic_reshaper.reshape(text)))


def _pdf_text(value: object) -> str:
    """Shape and XML-escape a value for use inside a reportlab paragraph."""
    return escape(_shape(str(value)))


def _rtl_paragraph(paragraph: Any) -> None:
    """Mark a Word paragraph right-to-left when it carries Arabic-script text.

    A no-op for Latin-only paragraphs, so the default template stays untouched. Shaping is not
    needed for Word: it uses the logical text plus these direction flags.
    """
    if not _ARABIC_SCRIPT.search(paragraph.text):
        return
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p_pr = paragraph._p.get_or_add_pPr()
    if p_pr.find(qn("w:bidi")) is None:
        p_pr.insert_element_before(OxmlElement("w:bidi"), *_DOCX_PPR_AFTER_BIDI)
    for run in paragraph.runs:
        r_pr = run._r.get_or_add_rPr()
        if r_pr.find(qn("w:rtl")) is None:
            r_pr.insert_element_before(OxmlElement("w:rtl"), *_DOCX_RPR_AFTER_RTL)


def render_quote_pdf(document: dict[str, Any]) -> bytes:
    """Render the canonical template payload to a PDF. reportlab is imported lazily so the rest
    of the application has no hard dependency on it."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = _quote_font_family()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        title=f"Quotation {document['reference']}",
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
    )
    body = ParagraphStyle("body", fontName=regular, fontSize=9, leading=12)
    title = ParagraphStyle("t", fontName=bold, fontSize=16, leading=20, spaceAfter=2 * mm)
    right = ParagraphStyle("r", parent=body, alignment=TA_RIGHT)
    heading = ParagraphStyle(
        "h", fontName=bold, fontSize=11, leading=14, spaceBefore=6 * mm, spaceAfter=2 * mm
    )

    story: list[Any] = [
        Paragraph(f"Quotation {_pdf_text(document['reference'])}", title),
        Paragraph(_pdf_text(document["organization"]), right),
        Spacer(1, 4 * mm),
        Paragraph("Customer", heading),
        Paragraph(
            "<br/>".join(
                f"{k}: {_pdf_text(v)}" for k, v in document["customer"].items() if v
            ),
            body,
        ),
        Spacer(1, 2 * mm),
        Paragraph(
            f"Currency: {_pdf_text(document['currency'])} &nbsp;&nbsp; "
            f"Valid until: {_pdf_text(document['valid_until'] or '-')}",
            body,
        ),
        Spacer(1, 4 * mm),
    ]

    header = ["#", "Description", "Qty", "Unit", "Unit price", "Total"]
    rows: list[list[str]] = [header]
    for line in document["lines"]:
        rows.append(
            [
                str(line.get("line_number", "")),
                _shape(str(line.get("description", ""))),
                str(line.get("quantity", "")),
                _shape(str(line.get("unit", ""))),
                str(line.get("unit_price", "")),
                str(line.get("line_total", "")),
            ]
        )
    rows.append(["", "", "", "", "TOTAL", str(document["total_amount"])])
    table = Table(
        rows,
        hAlign="LEFT",
        colWidths=[12 * mm, 62 * mm, 18 * mm, 18 * mm, 24 * mm, 26 * mm],
    )
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("FONTNAME", (0, 0), (-1, -1), regular),
                ("FONTNAME", (0, 0), (-1, 0), bold),
                ("SPAN", (0, -1), (4, -1)),
                ("ALIGN", (5, 0), (5, -1), "RIGHT"),
                ("FONTNAME", (4, -1), (5, -1), bold),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(table)

    if document.get("terms"):
        story.append(Paragraph("Terms", heading))
        story.append(Paragraph(_pdf_text(document["terms"]), body))
    if document.get("notes"):
        story.append(Paragraph("Notes", heading))
        story.append(Paragraph(_pdf_text(document["notes"]), body))

    doc.build(story)
    return buf.getvalue()


def render_quote_docx(document: dict[str, Any]) -> bytes:
    """Render the canonical template payload to a Word (.docx) file.

    python-docx is imported lazily so the rest of the application has no hard dependency on it.
    The layout mirrors ``render_quote_pdf`` so both formats carry the same information.
    """
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    buf = io.BytesIO()
    doc = Document()
    doc.core_properties.title = f"Quotation {document['reference']}"

    doc.add_heading(f"Quotation {document['reference']}", level=0)
    organization = doc.add_paragraph(document["organization"])
    organization.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    doc.add_heading("Customer", level=2)
    for key, value in document["customer"].items():
        if value:
            _rtl_paragraph(doc.add_paragraph(f"{key}: {value}"))

    doc.add_paragraph(
        f"Currency: {document['currency']}    Valid until: {document['valid_until'] or '-'}"
    )

    header = ["#", "Description", "Qty", "Unit", "Unit price", "Total"]
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Table Grid"
    for cell, text in zip(table.rows[0].cells, header, strict=True):
        cell.text = text
        _rtl_paragraph(cell.paragraphs[0])
        for run in cell.paragraphs[0].runs:
            run.bold = True

    for line in document["lines"]:
        cells = table.add_row().cells
        values = [
            str(line.get("line_number", "")),
            str(line.get("description", "")),
            str(line.get("quantity", "")),
            str(line.get("unit", "")),
            str(line.get("unit_price", "")),
            str(line.get("line_total", "")),
        ]
        for cell, text in zip(cells, values, strict=True):
            cell.text = text
            _rtl_paragraph(cell.paragraphs[0])
        cells[-1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT

    total_cells = table.add_row().cells
    totals_label = total_cells[0].merge(total_cells[4])
    totals_label.text = "TOTAL"
    totals_label.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    total_cells[-1].text = str(document["total_amount"])
    total_cells[-1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT

    if document.get("terms"):
        doc.add_heading("Terms", level=2)
        _rtl_paragraph(doc.add_paragraph(str(document["terms"])))
    if document.get("notes"):
        doc.add_heading("Notes", level=2)
        _rtl_paragraph(doc.add_paragraph(str(document["notes"])))

    doc.save(buf)
    return buf.getvalue()


def render_quote(document: dict[str, Any], fmt: QuoteDocumentFormat = "pdf") -> bytes:
    """Render the canonical template payload in the requested format (``pdf`` by default)."""
    if fmt == "docx":
        return render_quote_docx(document)
    return render_quote_pdf(document)
