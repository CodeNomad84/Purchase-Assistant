"""Import planning: decide, row by row, what confirming would do. Pure (no database access).

Identity policy (never merge on a guess):
* manufacturer + code both present  -> exact match on that pair is a SAFE match.
* code only (no manufacturer)       -> SAFE only against an existing product that also has that
                                       code and no manufacturer; any other code match is uncertain.
* neither code nor manufacturer     -> SAFE only against an existing product with the same
                                       normalized name, no code and no manufacturer.
Suppliers are NEVER created or merged from spreadsheet text: a supplier name resolves only when it
exactly matches (normalized) exactly one existing supplier of the organization. Otherwise the row
is flagged for review and its quote is not imported; the product is still imported if valid.
Uncertain candidates are never merged: a NEW product is planned, flagged POSSIBLE_DUPLICATE.
A SAFE match changes nothing on the existing product except adding an alias, supplier link
or quote; differing field values are reported, and the existing values are kept.
"""

import difflib
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from procurement.core.text import normalize_name
from procurement.legacy.models import Issue
from procurement.services.imports.rows import (
    NormalizedRow,
    RowResult,
    identity_codes,
    incomplete_reasons,
)

SUPPLIER_SIMILARITY: Final = 0.85
MAX_CANDIDATES: Final = 5


@dataclass(frozen=True)
class ExistingProduct:
    id: uuid.UUID
    name: str
    name_norm: str
    code_norm: str | None
    mfr_norm: str | None
    category: str | None
    unit_of_measure: str | None
    alias_norms: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ExistingSupplier:
    id: uuid.UUID
    name: str
    name_norm: str


@dataclass(frozen=True)
class QuoteKey:
    product_id: uuid.UUID
    supplier_id: uuid.UUID
    quoted_on: object
    unit_price: Decimal
    currency: str
    quantity: Decimal | None
    moq: Decimal | None
    lead_time_days: int | None


@dataclass
class CatalogSnapshot:
    products: list[ExistingProduct] = field(default_factory=list)
    suppliers: list[ExistingSupplier] = field(default_factory=list)
    links: set[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=set)  # (product, supplier)
    quotes: set[QuoteKey] = field(default_factory=set)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProductPlan(_Frozen):
    ref: int
    action: Literal["create", "match"]
    existing_id: uuid.UUID | None
    first_row: int
    review_reasons: list[str]
    candidate_ids: list[uuid.UUID]
    new_alias: str | None  # only for matches whose name differs from the catalog


class SupplierPlan(_Frozen):
    key: str
    name: str
    existing_id: uuid.UUID | None
    status: Literal["resolved", "unresolved", "ambiguous"]
    similar_to: list[str]


RowAction = Literal["create", "match", "same_product", "duplicate_row", "rejected"]
RowStatus = Literal["accepted", "review", "rejected", "skipped"]


class RowPlan(_Frozen):
    row: int
    sheet: str
    action: RowAction
    product_ref: int | None
    supplier_key: str | None
    link: Literal["new", "exists"] | None
    quote: Literal["new", "duplicate", "blocked"] | None  # blocked = supplier not resolved
    status: RowStatus
    issues: list[Issue]


class ImportPlan(_Frozen):
    rows: list[RowPlan]
    products: list[ProductPlan]
    suppliers: list[SupplierPlan]

    def counts(self) -> dict[str, int]:
        flagged = [p for p in self.products if p.action == "create" and p.review_reasons]
        return {
            "rows_total": len(self.rows),
            "rows_rejected": sum(r.action == "rejected" for r in self.rows),
            "rows_duplicate": sum(r.action == "duplicate_row" for r in self.rows),
            "products_to_create": sum(p.action == "create" for p in self.products),
            "products_flagged_for_review": len(flagged),
            "possible_duplicates": sum(
                "POSSIBLE_DUPLICATE" in p.review_reasons for p in self.products
            ),
            "products_matched_existing": sum(p.action == "match" for p in self.products),
            "aliases_to_add": sum(p.new_alias is not None for p in self.products),
            "rows_accepted": sum(r.status == "accepted" for r in self.rows),
            "rows_review": sum(r.status == "review" for r in self.rows),
            "suppliers_unresolved": sum(s.status != "resolved" for s in self.suppliers),
            "quotes_blocked": sum(r.quote == "blocked" for r in self.rows),
            "supplier_links_to_create": sum(r.link == "new" for r in self.rows),
            "quotes_to_create": sum(r.quote == "new" for r in self.rows),
            "quotes_duplicate": sum(r.quote == "duplicate" for r in self.rows),
        }

    def fingerprint(self) -> str:
        """Stable hash of the full plan: confirming binds to exactly what the user previewed."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


def _file_key(row: NormalizedRow) -> tuple[str, ...]:
    mfr, code, name = identity_codes(row)
    if mfr and code:
        return ("mc", mfr, code)
    if code:
        return ("c", code)
    return ("n", name, mfr or "")


def _resolve(
    row: NormalizedRow, catalog: CatalogSnapshot
) -> tuple[Literal["create", "match"], ExistingProduct | None, list[uuid.UUID], list[str]]:
    mfr, code, name = identity_codes(row)
    safe: list[ExistingProduct] = []
    uncertain: list[ExistingProduct] = []
    for p in catalog.products:
        if mfr and code:
            if p.mfr_norm == mfr and p.code_norm == code:
                safe.append(p)
            elif p.code_norm == code:
                uncertain.append(p)
        elif code:
            if p.code_norm == code and p.mfr_norm is None:
                safe.append(p)
            elif p.code_norm == code:
                uncertain.append(p)
        elif p.name_norm == name:
            if p.code_norm is None and p.mfr_norm == mfr:
                safe.append(p)
            else:
                uncertain.append(p)
    if len(safe) == 1:
        return "match", safe[0], [], []
    candidates = [*safe, *uncertain]
    reasons = ["POSSIBLE_DUPLICATE"] if candidates else []
    return "create", None, [p.id for p in candidates[:MAX_CANDIDATES]], reasons


def plan_import(results: list[RowResult], catalog: CatalogSnapshot) -> ImportPlan:
    products: dict[tuple[str, ...], ProductPlan] = {}
    product_rows: dict[int, NormalizedRow] = {}
    existing_by_id = {p.id: p for p in catalog.products}
    suppliers: dict[str, SupplierPlan] = {}
    known_suppliers: dict[str, list[ExistingSupplier]] = {}
    for existing_supplier in catalog.suppliers:
        known_suppliers.setdefault(existing_supplier.name_norm, []).append(existing_supplier)
    seen_row_keys: set[tuple[object, ...]] = set()
    plans: list[RowPlan] = []

    for result in results:
        norm = result.normalized
        if result.status == "rejected" or norm is None:
            plans.append(
                RowPlan(
                    row=result.row,
                    sheet=result.sheet,
                    action="rejected",
                    product_ref=None,
                    supplier_key=None,
                    link=None,
                    quote=None,
                    status="rejected",
                    issues=result.issues,
                )
            )
            continue
        issues = list(result.issues)
        key = _file_key(norm)
        plan = products.get(key)
        if plan is None:
            action, existing, candidates, reasons = _resolve(norm, catalog)
            all_reasons = [*reasons, *incomplete_reasons(norm)] if action == "create" else []
            alias = (
                norm.name
                if existing is not None
                and identity_codes(norm)[2] != existing.name_norm
                and identity_codes(norm)[2] not in existing.alias_norms
                else None
            )
            plan = ProductPlan(
                ref=len(products),
                action=action,
                existing_id=existing.id if existing else None,
                first_row=result.row,
                review_reasons=all_reasons,
                candidate_ids=candidates,
                new_alias=alias,
            )
            products[key] = plan
            product_rows[plan.ref] = norm
        else:
            first = product_rows[plan.ref]
            for label, a, b in (
                ("category", first.category, norm.category),
                ("unit_of_measure", first.unit_of_measure, norm.unit_of_measure),
            ):
                if a and b and a != b:
                    issues.append(_differs(label, f"row {plan.first_row}"))
        if plan.action == "match" and plan.existing_id is not None:
            existing = existing_by_id[plan.existing_id]
            for label, mine, theirs in (
                ("category", norm.category, existing.category),
                ("unit_of_measure", norm.unit_of_measure, existing.unit_of_measure),
            ):
                if mine and theirs and mine != theirs:
                    issues.append(_differs(label, "the catalog"))

        supplier_key: str | None = None
        link: Literal["new", "exists"] | None = None
        quote: Literal["new", "duplicate", "blocked"] | None = None
        if norm.supplier_name:
            supplier_key = normalize_name(norm.supplier_name)
            if supplier_key not in suppliers:
                matches = known_suppliers.get(supplier_key, [])
                exact = matches[0] if len(matches) == 1 else None
                suppliers[supplier_key] = SupplierPlan(
                    key=supplier_key,
                    name=exact.name if exact else norm.supplier_name,
                    existing_id=exact.id if exact else None,
                    status="resolved"
                    if exact
                    else ("ambiguous" if len(matches) > 1 else "unresolved"),
                    similar_to=[] if matches else _similar_names(supplier_key, catalog),
                )
            sp = suppliers[supplier_key]
            if sp.status != "resolved":
                similar = (
                    f" Similar existing suppliers: {', '.join(sp.similar_to)}."
                    if sp.similar_to
                    else ""
                )
                issues.append(
                    Issue(
                        code="SUPPLIER_AMBIGUOUS"
                        if sp.status == "ambiguous"
                        else "SUPPLIER_UNRESOLVED",
                        severity="warning",
                        field="supplier_name",
                        message=(
                            f"'{norm.supplier_name}' matches several suppliers"
                            if sp.status == "ambiguous"
                            else f"'{norm.supplier_name}' is not an existing supplier"
                        )
                        + "; no supplier was created or linked and no quote will be imported "
                        f"for this row.{similar}",
                    )
                )
                quote = "blocked" if norm.has_quote else None
            else:
                link = (
                    "exists"
                    if plan.existing_id is not None
                    and sp.existing_id is not None
                    and (plan.existing_id, sp.existing_id) in catalog.links
                    else "new"
                )
            if norm.has_quote and sp.status == "resolved":
                assert norm.unit_price is not None and norm.currency is not None
                exists = (
                    plan.existing_id is not None
                    and sp.existing_id is not None
                    and QuoteKey(
                        plan.existing_id,
                        sp.existing_id,
                        norm.quoted_on,
                        norm.unit_price,
                        norm.currency,
                        norm.quantity,
                        norm.moq,
                        norm.lead_time_days,
                    )
                    in catalog.quotes
                )
                quote = "duplicate" if exists else "new"

        row_key: tuple[object, ...] = (
            plan.ref,
            supplier_key,
            norm.unit_price,
            norm.currency,
            norm.quantity,
            norm.moq,
            norm.lead_time_days,
            norm.quoted_on,
        )
        repeated = row_key in seen_row_keys
        seen_row_keys.add(row_key)
        is_first_product_row = plan.first_row == result.row
        if repeated:
            action_label: RowAction = "duplicate_row"
            issues.append(
                Issue(
                    code="DUPLICATE_ROW",
                    severity="warning",
                    message="identical to an earlier row in this file; skipped",
                )
            )
            link = quote = None
        else:
            if is_first_product_row:
                action_label = plan.action
            else:  # another row for a product already planned earlier in this file
                action_label = "match" if plan.action == "match" else "same_product"
            if not is_first_product_row and supplier_key is None:
                action_label = "duplicate_row"
                issues.append(
                    Issue(
                        code="DUPLICATE_ROW",
                        severity="warning",
                        message=f"same product as row {plan.first_row}; nothing new to import",
                    )
                )
        needs_review = quote == "blocked" or (
            supplier_key is not None and suppliers[supplier_key].status != "resolved"
        )
        if is_first_product_row and plan.action == "create" and plan.review_reasons:
            needs_review = True
        row_status: RowStatus = (
            "skipped"
            if action_label == "duplicate_row"
            else "review"
            if needs_review
            else "accepted"
        )
        plans.append(
            RowPlan(
                row=result.row,
                sheet=result.sheet,
                action=action_label,
                product_ref=plan.ref,
                supplier_key=supplier_key,
                link=link,
                quote=quote,
                status=row_status,
                issues=issues,
            )
        )
    return ImportPlan(
        rows=plans,
        products=sorted(products.values(), key=lambda p: p.ref),
        suppliers=list(suppliers.values()),
    )


def _differs(label: str, where: str) -> Issue:
    return Issue(
        code="FIELD_DIFFERS",
        severity="warning",
        field=label,
        message=f"{label} differs from {where}; the existing value is kept",
    )


def _similar_names(key: str, catalog: CatalogSnapshot) -> list[str]:
    return sorted(
        {
            sup.name
            for sup in catalog.suppliers
            if sup.name_norm != key
            and difflib.SequenceMatcher(None, key, sup.name_norm).ratio() >= SUPPLIER_SIMILARITY
        }
    )[:MAX_CANDIDATES]
