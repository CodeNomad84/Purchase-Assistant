import uuid
from decimal import Decimal as D

import pytest

from procurement.core.text import normalize_name
from procurement.legacy.models import RawRecord
from procurement.services.imports.mapping import (
    MappingError,
    auto_map,
    validate_mapping,
)
from procurement.services.imports.plan import (
    CatalogSnapshot,
    ExistingProduct,
    ExistingSupplier,
    QuoteKey,
    plan_import,
)
from procurement.services.imports.rows import RowResult, normalize_row

MAP = {
    "name": "Name",
    "product_code": "Code",
    "manufacturer": "Mfr",
    "supplier_name": "Supplier",
    "unit_price": "Price",
    "currency": "Cur",
    "quantity": "Qty",
    "moq": "MOQ",
    "quoted_on": "Date",
    "category": "Cat",
    "unit_of_measure": "Unit",
}


def rec(row: int = 2, **fields: str | None) -> RawRecord:
    return RawRecord(
        idempotency_key=f"k{row}",
        file_sha256="0" * 64,
        source_path="f.csv",
        table="csv",
        row=row,
        ordinal=row - 1,
        raw_fields={MAP_INV[k]: v for k, v in fields.items()},
    )


MAP_INV = {
    "name": "Name",
    "code": "Code",
    "mfr": "Mfr",
    "sup": "Supplier",
    "price": "Price",
    "cur": "Cur",
    "qty": "Qty",
    "moq": "MOQ",
    "date": "Date",
    "cat": "Cat",
    "unit": "Unit",
}
FULL = {**MAP, "lead_time_days": "Lead"}


def norm(row: int = 2, **f: str | None) -> RowResult:
    return normalize_row(rec(row, **f), MAP)


def codes(result: RowResult) -> set[str]:
    return {i.code for i in result.issues if i.severity == "error"}


# ---------------------------------------------------------------- mapping
def test_auto_map_recognises_aliases_and_reports_ambiguity() -> None:
    fields, ambiguous = auto_map(["Item Name", "SKU", "Brand", "Price", "Unit Price", "Notes"])
    assert fields["name"] == "Item Name" and fields["product_code"] == "SKU"
    assert "unit_price" not in fields and set(ambiguous["unit_price"]) == {"Price", "Unit Price"}


def test_validate_mapping_rules() -> None:
    cols = ["A", "B"]
    assert validate_mapping({"name": "A", "model": ""}, cols) == {"name": "A"}
    with pytest.raises(MappingError, match="required"):
        validate_mapping({"model": "A"}, cols)
    with pytest.raises(MappingError, match="does not exist"):
        validate_mapping({"name": "Z"}, cols)
    with pytest.raises(MappingError, match="only one"):
        validate_mapping({"name": "A", "model": "A"}, cols)
    with pytest.raises(MappingError, match="unknown field"):
        validate_mapping({"name": "A", "bogus": "B"}, cols)


# ---------------------------------------------------------------- row validation
def test_valid_quote_row_uses_decimals() -> None:
    r = norm(
        name="Bolt", sup="Acme", price="0.29", cur="eur", qty="1000", moq="500", date="2026-09-01"
    )
    assert r.status == "ok" and r.normalized is not None
    n = r.normalized
    assert (n.unit_price, n.currency, n.quantity, n.moq) == (D("0.29"), "EUR", D("1000"), D("500"))


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"name": None}, "MISSING_REQUIRED_FIELD"),
        ({"name": "Bolt", "sup": "A", "price": "1.00"}, "CURRENCY_MISSING"),
        ({"name": "Bolt", "price": "1.00", "cur": "EUR"}, "SUPPLIER_MISSING"),
        ({"name": "Bolt", "sup": "A", "price": "$1.00"}, "AMBIGUOUS_CURRENCY"),
        ({"name": "Bolt", "sup": "A", "price": "1", "cur": "XXQ"}, "INVALID_CURRENCY"),
        ({"name": "Bolt", "sup": "A", "price": "-1", "cur": "EUR"}, "NEGATIVE_AMOUNT"),
        ({"name": "Bolt", "sup": "A", "price": "abc", "cur": "EUR"}, None),
        (
            {"name": "Bolt", "sup": "A", "price": "1", "cur": "EUR", "qty": "0"},
            "NON_POSITIVE_QUANTITY",
        ),
        ({"name": "Bolt", "sup": "A", "price": "1 EUR", "cur": "USD"}, "CURRENCY_CONFLICT"),
        (
            {"name": "Bolt", "sup": "A", "price": "1", "cur": "EUR", "date": "03/04/2026"},
            "AMBIGUOUS_DATE",
        ),
    ],
)
def test_invalid_rows_are_rejected_not_repaired(
    fields: dict[str, str | None], code: str | None
) -> None:
    r = norm(**fields)
    assert r.status == "rejected" and r.normalized is None
    if code:
        assert code in codes(r)
    else:
        assert codes(r)  # some error reported


def test_ambiguous_number_format_is_rejected_not_guessed() -> None:
    r = norm(name="Bolt", sup="A", price="1", cur="EUR", qty="1,000")
    assert r.status == "rejected" and codes(r)


def test_embedded_currency_is_accepted_when_consistent() -> None:
    r = norm(name="Bolt", sup="A", price="12.50 EUR")
    assert r.normalized is not None and r.normalized.currency == "EUR"


def test_quote_details_without_price_are_ignored_with_warning() -> None:
    r = norm(name="Bolt", cur="EUR", moq="5")
    assert r.status == "ok" and r.normalized is not None
    assert r.normalized.currency is None and r.normalized.moq is None
    assert any(i.code == "QUOTE_DETAILS_WITHOUT_PRICE" for i in r.issues)


# ---------------------------------------------------------------- planning
def existing(name: str, code: str | None, mfr: str | None, **kw: object) -> ExistingProduct:
    return ExistingProduct(
        id=uuid.uuid4(),
        name=name,
        name_norm=normalize_name(name),
        code_norm=normalize_name(code) if code else None,
        mfr_norm=normalize_name(mfr) if mfr else None,
        category=kw.get("category"),  # type: ignore[arg-type]
        unit_of_measure=None,
    )


def test_safe_match_on_manufacturer_and_code_adds_nothing_new_product() -> None:
    p = existing("Hex bolt", "HB-1", "Acme")
    plan = plan_import([norm(name="HEX  Bolt M10", code="hb-1", mfr="ACME")], CatalogSnapshot([p]))
    [prod] = plan.products
    assert prod.action == "match" and prod.existing_id == p.id
    assert prod.new_alias == "HEX Bolt M10"  # different name becomes an alias, no overwrite
    assert plan.counts()["products_to_create"] == 0


def test_same_code_other_manufacturer_is_possible_duplicate_never_merged() -> None:
    p = existing("Hex bolt", "HB-1", "Acme")
    plan = plan_import([norm(name="Hex bolt", code="HB-1", mfr="Other")], CatalogSnapshot([p]))
    [prod] = plan.products
    assert prod.action == "create" and "POSSIBLE_DUPLICATE" in prod.review_reasons
    assert prod.candidate_ids == [p.id]
    assert plan.counts()["possible_duplicates"] == 1


def test_code_only_matches_only_a_product_without_manufacturer() -> None:
    bare = existing("Bolt", "X1", None)
    with_mfr = existing("Bolt", "X2", "Acme")
    plan = plan_import(
        [norm(2, name="Bolt", code="x1"), norm(3, name="Bolt", code="x2")],
        CatalogSnapshot([bare, with_mfr]),
    )
    first, second = plan.products
    assert first.action == "match" and first.existing_id == bare.id
    assert second.action == "create" and "POSSIBLE_DUPLICATE" in second.review_reasons


def test_name_only_match_needs_no_codes_on_either_side() -> None:
    plain = existing("Stretch film", None, None)
    coded = existing("Glove", "G-1", None)
    plan = plan_import(
        [norm(2, name="stretch  FILM"), norm(3, name="Glove")], CatalogSnapshot([plain, coded])
    )
    a, b = plan.products
    assert a.action == "match"
    assert b.action == "create" and "POSSIBLE_DUPLICATE" in b.review_reasons


def test_incomplete_new_products_are_flagged_for_review() -> None:
    plan = plan_import([norm(name="Mystery part")], CatalogSnapshot())
    [prod] = plan.products
    assert {"MISSING_PRODUCT_CODE", "MISSING_MANUFACTURER", "MISSING_UNIT"} <= set(
        prod.review_reasons
    )
    complete = plan_import(
        [norm(name="P", code="C", mfr="M", cat="Cat", unit="pcs")], CatalogSnapshot()
    )
    assert complete.products[0].review_reasons == []


def sup(name: str) -> ExistingSupplier:
    return ExistingSupplier(uuid.uuid4(), name, normalize_name(name))


def test_same_product_rows_in_file_share_one_product_and_identical_rows_are_skipped() -> None:
    rows = [
        norm(2, name="Bolt", code="B", mfr="M", sup="Acme", price="1", cur="EUR"),
        norm(3, name="Bolt", code="B", mfr="M", sup="Beta", price="2", cur="EUR"),
        norm(4, name="Bolt", code="B", mfr="M", sup="Acme", price="1", cur="EUR"),  # exact repeat
    ]
    plan = plan_import(rows, CatalogSnapshot(suppliers=[sup("Acme"), sup("Beta")]))
    assert len(plan.products) == 1
    assert [r.action for r in plan.rows] == ["create", "same_product", "duplicate_row"]
    assert [r.status for r in plan.rows] == [
        "review",
        "accepted",
        "skipped",
    ]  # 1st: incomplete product
    c = plan.counts()
    assert (
        c["quotes_to_create"] == 2 and c["suppliers_unresolved"] == 0 and c["rows_duplicate"] == 1
    )


def test_unknown_supplier_is_never_created_and_its_quote_is_blocked() -> None:
    plan = plan_import(
        [
            norm(
                2,
                name="Bolt",
                code="B",
                mfr="M",
                cat="C",
                unit="pcs",
                sup="Nobody Ltd",
                price="1",
                cur="USD",
            )
        ],
        CatalogSnapshot(),
    )
    [row] = plan.rows
    assert row.quote == "blocked" and row.link is None and row.status == "review"
    assert any(i.code == "SUPPLIER_UNRESOLVED" for i in row.issues)
    [supplier] = plan.suppliers
    assert supplier.status == "unresolved" and supplier.existing_id is None
    c = plan.counts()
    assert (c["products_to_create"], c["quotes_to_create"], c["quotes_blocked"]) == (1, 0, 1)
    assert c["suppliers_unresolved"] == 1 and c["rows_review"] == 1


def test_duplicate_supplier_names_are_ambiguous_and_never_chosen() -> None:
    twins = [sup("Acme"), sup("ACME")]  # same normalized name, two records
    plan = plan_import(
        [norm(2, name="Bolt", code="B", mfr="M", sup="Acme", price="1", cur="USD")],
        CatalogSnapshot(suppliers=twins),
    )
    [supplier] = plan.suppliers
    assert supplier.status == "ambiguous" and supplier.existing_id is None
    assert plan.rows[0].quote == "blocked"
    assert any(i.code == "SUPPLIER_AMBIGUOUS" for i in plan.rows[0].issues)


def test_supplier_match_is_exact_normalized_and_case_insensitive() -> None:
    plan = plan_import(
        [norm(2, name="Bolt", code="B", mfr="M", sup="  acme   corp ", price="1", cur="USD")],
        CatalogSnapshot(suppliers=[sup("Acme Corp")]),
    )
    assert plan.suppliers[0].status == "resolved" and plan.rows[0].quote == "new"


def test_existing_quote_is_detected_as_duplicate_but_new_price_is_not() -> None:
    p = existing("Bolt", "B", "M")
    s = ExistingSupplier(uuid.uuid4(), "Acme", "acme")
    key = QuoteKey(p.id, s.id, None, D("1.0000"), "EUR", None, None, None)
    snap = CatalogSnapshot([p], [s], {(p.id, s.id)}, {key})
    same = norm(2, name="Bolt", code="B", mfr="M", sup="ACME", price="1", cur="EUR")
    changed = norm(3, name="Bolt", code="B", mfr="M", sup="ACME", price="1.10", cur="EUR")
    plan = plan_import([same, changed], snap)
    assert [r.quote for r in plan.rows] == ["duplicate", "new"]
    assert plan.rows[0].link == "exists"
    assert plan.counts()["suppliers_unresolved"] == 0


def test_similar_supplier_is_reported_but_not_linked_or_merged() -> None:
    s = sup("Brandt Fasteners GmbH")
    plan = plan_import(
        [norm(name="Bolt", sup="Brandt Fasteners GmbH.", price="1", cur="EUR")],
        CatalogSnapshot(suppliers=[s]),
    )
    [supplier] = plan.suppliers
    assert supplier.existing_id is None and supplier.similar_to == ["Brandt Fasteners GmbH"]
    [issue] = [i for i in plan.rows[0].issues if i.code == "SUPPLIER_UNRESOLVED"]
    assert "Brandt Fasteners GmbH" in issue.message and plan.rows[0].quote == "blocked"


def test_rejected_rows_are_planned_as_rejected_and_fingerprint_is_stable() -> None:
    rows = [norm(2, name=None), norm(3, name="Ok", code="C", mfr="M")]
    a = plan_import(rows, CatalogSnapshot())
    b = plan_import(rows, CatalogSnapshot())
    assert a.rows[0].action == "rejected" and a.counts()["rows_rejected"] == 1
    assert a.fingerprint() == b.fingerprint()
    c = plan_import([*rows, norm(4, name="Another", code="D", mfr="M")], CatalogSnapshot())
    assert c.fingerprint() != a.fingerprint()
