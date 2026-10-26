"""Pure quotation-import logic: row normalization, mapping, planning decisions."""

import uuid
from datetime import date
from decimal import Decimal

import pytest

from procurement.core.text import normalize_name
from procurement.legacy.models import RawRecord
from procurement.models.enums import InquiryStatus, QuoteStatus, SupplierStatus
from procurement.services.imports import quotation_mapping as qm
from procurement.services.imports.quotation_plan import (
    InquirySnap,
    QuotationSnapshot,
    QuoteSnap,
    SupplierSnap,
    plan_quotation_import,
)
from procurement.services.imports.quotation_rows import normalize_quotation_row
from procurement.services.quotation.domain import InquiryLineRef

TODAY = date(2026, 10, 26)
MAP = {k: k for k in qm.FIELD_LABELS}


def rec(row: int = 2, **values: str) -> RawRecord:
    base = {
        "inquiry_reference": "RFQ-1",
        "supplier_name": "Acme",
        "quotation_reference": "Q1",
        "currency": "EUR",
        "line_number": "1",
        "quantity": "10",
        "unit_price": "2.5",
    }
    base.update(values)
    return RawRecord(
        idempotency_key=f"k{row}",
        file_sha256="0" * 64,
        source_path="f.csv",
        table="csv",
        row=row,
        ordinal=row - 1,
        raw_fields=dict(base),
    )


def norm(**values: str):  # type: ignore[no-untyped-def]
    return normalize_quotation_row(rec(**values), MAP)


def test_valid_row_is_decimal_and_keeps_text_exactly() -> None:
    r = norm(quotation_reference="  ف-۱ ")
    assert r.status == "ok" and r.normalized is not None
    assert r.normalized.unit_price == Decimal("2.5")
    assert r.normalized.quotation_reference == "ف-۱"
    assert r.key == (normalize_name("RFQ-1"), normalize_name("Acme"), normalize_name("ف-۱"))


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("unit_price", "0.12345", "PRECISION_EXCEEDED"),
        ("unit_price", "-1", "NEGATIVE_AMOUNT"),
        ("unit_price", "", "MISSING_REQUIRED_FIELD"),
        ("unit_price", "1.234", "AMBIGUOUS_DECIMAL"),
        ("quantity", "0", "NON_POSITIVE_QUANTITY"),
        ("quantity", "1.1234567", "PRECISION_EXCEEDED"),
        ("currency", "XXX1", "INVALID_CURRENCY"),
        ("currency", "rial", "AMBIGUOUS_CURRENCY"),
        ("currency", "تومان", "UNSUPPORTED_DENOMINATION"),  # no implicit denomination changes
        ("line_number", "1.5", "INVALID_LINE_NUMBER"),
        ("lead_time_days", "2.5", "INVALID_LEAD_TIME"),
        ("quoted_on", "03/04/2026", "AMBIGUOUS_DATE"),
        ("quoted_on", "1405/01/01", "UNSUPPORTED_CALENDAR"),
        ("inquiry_reference", "", "MISSING_REQUIRED_FIELD"),
    ],
)
def test_invalid_values_reject_the_row(field: str, value: str, code: str) -> None:
    r = norm(**{field: value})
    assert r.status == "rejected" and r.normalized is None
    assert code in {i.code for i in r.issues}


def test_display_zeros_are_not_extra_precision_but_significant_digits_are() -> None:
    assert norm(unit_price="0.12340").normalized.unit_price == Decimal("0.1234")  # type: ignore[union-attr]
    assert norm(quantity="100.000000").normalized.quantity == Decimal("100")  # type: ignore[union-attr]
    assert norm(unit_price="0.12341").status == "rejected"


def test_currency_comes_from_column_or_price_text_and_must_not_conflict() -> None:
    assert norm(currency="", unit_price="EUR 3").normalized.currency == "EUR"  # type: ignore[union-attr]
    r = norm(currency="USD", unit_price="EUR 3")
    assert "CURRENCY_CONFLICT" in {i.code for i in r.issues}
    assert norm(currency="", unit_price="3").normalized.currency is None  # type: ignore[union-attr]


def test_bad_row_still_carries_its_quotation_key() -> None:
    r = norm(quantity="abc")
    assert r.normalized is None and r.key is not None  # poisons only its own quotation


def test_mapping_is_alias_based_and_never_guesses_ambiguous_columns() -> None:
    fields, ambiguous = qm.auto_map(["Vendor", "Supplier", "Qty", "Unit Price", "Whatever"])
    assert "supplier_name" not in fields and ambiguous["supplier_name"] == ["Vendor", "Supplier"]
    assert fields["quantity"] == "Qty"
    with pytest.raises(qm.MappingError):
        qm.validate_mapping({"quantity": "Qty", "unit_price": "Qty"}, ["Qty"])
    with pytest.raises(qm.MappingError):
        qm.validate_mapping({"nope": "Qty"}, ["Qty"])


def test_template_header_maps_completely_onto_canonical_fields() -> None:
    fields, ambiguous = qm.auto_map(qm.TEMPLATE_COLUMNS)
    assert not ambiguous and not qm.missing_required(fields)
    assert set(fields) == set(qm.FIELD_LABELS)
    text = qm.template_csv()
    assert text.splitlines()[0].split(",") == list(qm.TEMPLATE_COLUMNS)


def snapshot(
    status: SupplierStatus = SupplierStatus.APPROVED,
    quote: QuoteSnap | None = None,
) -> tuple[QuotationSnapshot, uuid.UUID, uuid.UUID]:
    inquiry, supplier = uuid.uuid4(), uuid.uuid4()
    snap = QuotationSnapshot()
    snap.inquiries[normalize_name("RFQ-1")] = [
        InquirySnap(inquiry, "RFQ-1", InquiryStatus.OPEN, (InquiryLineRef(1, Decimal(10), "pcs"),))
    ]
    snap.suppliers = [SupplierSnap(supplier, "Acme", normalize_name("Acme"), status)]
    if quote is not None:
        snap.quotes = [quote]
    return snap, inquiry, supplier


def test_plan_resolves_only_existing_suppliers_and_never_merges_near_names() -> None:
    snap, _, _ = snapshot()
    plan = plan_quotation_import([norm(supplier_name="Acme Ltd")], snap, today=TODAY)
    [g] = plan.groups
    assert g.action == "rejected" and g.supplier_id is None
    assert any(i.code == "SUPPLIER_NOT_FOUND" for i in g.issues)
    assert plan.importable() == []


def test_plan_create_unchanged_revise_and_fingerprint_stability() -> None:
    snap, inquiry, supplier = snapshot()
    first = plan_quotation_import([norm()], snap, today=TODAY)
    [g] = first.groups
    assert g.action == "create" and g.status == "accepted" and g.total_amount == "25.0000"
    assert first.fingerprint() == plan_quotation_import([norm()], snap, today=TODAY).fingerprint()

    assert g.content_sha256 is not None
    existing = QuoteSnap(
        uuid.uuid4(),
        inquiry,
        supplier,
        "q1",
        QuoteStatus.RECEIVED,
        3,
        g.content_sha256,
        Decimal("25"),
        "EUR",
    )
    snap2, _, _ = snapshot(quote=existing)
    snap2.inquiries = snap.inquiries
    snap2.suppliers = snap.suppliers
    same = plan_quotation_import([norm()], snap2, today=TODAY)
    assert same.groups[0].action == "unchanged" and same.groups[0].status == "skipped"
    changed = plan_quotation_import([norm(unit_price="3")], snap2, today=TODAY)
    c = changed.groups[0]
    assert c.action == "revise" and c.status == "review" and c.existing_revision == 3
    assert c.previous_total == "25"
    assert changed.fingerprint() != first.fingerprint()


def test_blocked_supplier_rejected_and_unapproved_flagged_not_hidden() -> None:
    blocked, _, _ = snapshot(SupplierStatus.BLOCKED)
    assert plan_quotation_import([norm()], blocked, today=TODAY).groups[0].action == "rejected"
    pending, _, _ = snapshot(SupplierStatus.PENDING_REVIEW)
    g = plan_quotation_import([norm()], pending, today=TODAY).groups[0]
    assert g.action == "create" and g.status == "review"
    assert "SUPPLIER_NOT_APPROVED" in {i.code for i in g.issues}


def test_one_bad_row_rejects_its_whole_quotation_but_not_others() -> None:
    snap, _, _ = snapshot()
    rows = [
        normalize_quotation_row(rec(2), MAP),
        normalize_quotation_row(rec(3, line_number="2", quantity="x"), MAP),
        normalize_quotation_row(rec(4, quotation_reference="Q2"), MAP),
    ]
    plan = plan_quotation_import(rows, snap, today=TODAY)
    by_ref = {g.quotation_reference: g for g in plan.groups}
    assert by_ref["Q1"].action == "rejected" and "ROW_REJECTED" in {
        i.code for i in by_ref["Q1"].issues
    }
    assert by_ref["Q2"].action == "create"
    assert [r.status for r in plan.rows] == ["rejected", "rejected", "accepted"]
