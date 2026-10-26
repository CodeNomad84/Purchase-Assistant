"""Quotation import planning: decide, quotation by quotation, what confirming would do.

Pure (no database access): the service passes a snapshot. Identity policy:
* a request resolves only by exact (normalized) reference within the organization;
* a supplier resolves only by exact (normalized) name against EXISTING suppliers. Imports never
  create, merge or approve suppliers; anything else is an error listing similar names;
* one quotation per (request, supplier). The same reference again with different terms becomes a
  NEW REVISION (never an overwrite); identical terms are skipped as unchanged; a different
  reference for that pair is an error (the reference is immutable);
* a quotation containing any invalid row is rejected as a whole - never imported partially, since
  a partial set of lines would produce a wrong total.
Validation of commercial content is delegated to services.quotation.domain, the same code manual
entry uses.
"""

import difflib
import hashlib
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from procurement.legacy.models import Issue
from procurement.models.enums import InquiryStatus, QuoteStatus, SupplierStatus
from procurement.schemas.quotation import QuotationContent, QuotationLineIn
from procurement.services.imports.quotation_mapping import GROUP_FIELDS
from procurement.services.imports.quotation_rows import QuotationRow, QuotationRowResult
from procurement.services.quotation.domain import (
    MONEY_QUANTUM,
    InquiryLineRef,
    QuotationRuleError,
    build_revision,
    missing_lines,
)
from procurement.services.rfq.lifecycle import ACCEPTS_QUOTATIONS

SUPPLIER_SIMILARITY: Final = 0.85
MAX_CANDIDATES: Final = 5
_OPEN: Final = ACCEPTS_QUOTATIONS
_REVISABLE: Final = (QuoteStatus.RECEIVED, QuoteStatus.UNDER_REVIEW)
_HEADER_ATTR: Final = {
    "quoted_on": "quoted_on",
    "valid_until": "valid_until",
    "currency": "currency",
    "payment_terms": "payment_terms",
    "lead_time_days": "lead_time_days",
    "total_amount": "total_amount",
}


@dataclass(frozen=True)
class InquirySnap:
    id: uuid.UUID
    reference: str
    status: InquiryStatus
    lines: tuple[InquiryLineRef, ...]


@dataclass(frozen=True)
class SupplierSnap:
    id: uuid.UUID
    name: str
    name_norm: str
    status: SupplierStatus


@dataclass(frozen=True)
class QuoteSnap:
    id: uuid.UUID
    inquiry_id: uuid.UUID
    supplier_id: uuid.UUID
    reference: str | None
    status: QuoteStatus
    latest_revision: int
    latest_fingerprint: str
    latest_total: Decimal
    latest_currency: str


@dataclass
class QuotationSnapshot:
    inquiries: dict[str, list[InquirySnap]] = field(default_factory=dict)  # by normalized reference
    suppliers: list[SupplierSnap] = field(default_factory=list)
    quotes: list[QuoteSnap] = field(default_factory=list)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


GroupAction = Literal["create", "revise", "unchanged", "rejected"]
GroupStatus = Literal["accepted", "review", "rejected", "skipped"]


class GroupPlan(_Frozen):
    index: int
    inquiry_reference: str
    supplier_name: str
    quotation_reference: str
    action: GroupAction
    status: GroupStatus
    inquiry_id: uuid.UUID | None
    supplier_id: uuid.UUID | None
    existing_quote_id: uuid.UUID | None
    existing_revision: int | None
    previous_total: str | None
    previous_currency: str | None
    currency: str | None
    total_amount: str | None
    line_count: int
    rows: list[int]
    sheet: str
    content: dict[str, Any] | None  # QuotationContent as JSON, present when valid
    content_sha256: str | None
    issues: list[Issue]


class RowPlan(_Frozen):
    row: int
    sheet: str
    group_index: int | None
    status: GroupStatus
    issues: list[Issue]


class QuotationImportPlan(_Frozen):
    groups: list[GroupPlan]
    rows: list[RowPlan]

    def importable(self) -> list[GroupPlan]:
        return [g for g in self.groups if g.action in ("create", "revise")]

    def counts(self) -> dict[str, int]:
        return {
            "rows_total": len(self.rows),
            "rows_rejected": sum(r.status == "rejected" for r in self.rows),
            "quotations_total": len(self.groups),
            "quotations_to_create": sum(g.action == "create" for g in self.groups),
            "quotations_to_revise": sum(g.action == "revise" for g in self.groups),
            "quotations_unchanged": sum(g.action == "unchanged" for g in self.groups),
            "quotations_rejected": sum(g.action == "rejected" for g in self.groups),
            "quotations_needing_review": sum(g.status == "review" for g in self.groups),
            "lines_to_import": sum(g.line_count for g in self.importable()),
        }

    def fingerprint(self) -> str:
        """Hash of the full plan: confirming binds to exactly what the user previewed."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


def _issue(code: str, message: str, field: str | None = None, severity: str = "error") -> Issue:
    return Issue(code=code, message=message, field=field, severity=severity)


def _similar(key: str, suppliers: list[SupplierSnap]) -> list[str]:
    return sorted(
        {
            s.name
            for s in suppliers
            if s.name_norm != key
            and difflib.SequenceMatcher(None, key, s.name_norm).ratio() >= SUPPLIER_SIMILARITY
        }
    )[:MAX_CANDIDATES]


def plan_quotation_import(
    results: list[QuotationRowResult], snapshot: QuotationSnapshot, *, today: date
) -> QuotationImportPlan:
    by_key: dict[tuple[str, str, str], list[QuotationRowResult]] = defaultdict(list)
    order: list[tuple[str, str, str]] = []
    standalone: list[QuotationRowResult] = []
    for res in results:
        if res.key is None:
            standalone.append(res)
            continue
        if res.key not in by_key:
            order.append(res.key)
        by_key[res.key].append(res)

    suppliers_by_norm: dict[str, list[SupplierSnap]] = defaultdict(list)
    for sup in snapshot.suppliers:
        suppliers_by_norm[sup.name_norm].append(sup)
    quote_by_pair = {(q.inquiry_id, q.supplier_id): q for q in snapshot.quotes}
    ref_owner = {
        (q.supplier_id, q.reference.casefold()): q.inquiry_id
        for q in snapshot.quotes
        if q.reference
    }

    groups: list[GroupPlan] = []
    row_issues: dict[tuple[str, int], list[Issue]] = defaultdict(list)
    row_group: dict[tuple[str, int], int] = {}
    planned_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    planned_refs: dict[tuple[uuid.UUID, str], uuid.UUID] = {}

    for index, key in enumerate(order):
        members = by_key[key]
        good = [m.normalized for m in members if m.normalized is not None]
        assert members[0].key_text is not None  # grouped rows always have a key
        raw_inquiry, raw_supplier, raw_reference = members[0].key_text
        issues: list[Issue] = []
        for m in members:
            row_group[(m.sheet, m.row)] = index
        if len(good) != len(members):
            issues.append(
                _issue(
                    "ROW_REJECTED",
                    "One or more rows of this quotation are invalid; a quotation is never "
                    "imported partially.",
                )
            )

        inquiry_snap, supplier_snap = None, None
        existing: QuoteSnap | None = None
        content: QuotationContent | None = None
        draft_total: Decimal | None = None
        draft_sha: str | None = None
        action: GroupAction = "rejected"
        previous_total: str | None = None
        previous_currency: str | None = None

        # --- request
        candidates = snapshot.inquiries.get(key[0], [])
        if len(candidates) == 1:
            inquiry_snap = candidates[0]
            if inquiry_snap.status not in _OPEN:
                issues.append(
                    _issue(
                        "INQUIRY_NOT_OPEN",
                        f"request {inquiry_snap.reference} is {inquiry_snap.status.value} and "
                        "takes no quotations",
                        "inquiry_reference",
                    )
                )
        elif candidates:
            issues.append(
                _issue(
                    "INQUIRY_AMBIGUOUS",
                    f"'{raw_inquiry}' matches several requests",
                    "inquiry_reference",
                )
            )
        else:
            issues.append(
                _issue(
                    "INQUIRY_NOT_FOUND",
                    f"'{raw_inquiry}' is not an existing request in this organization",
                    "inquiry_reference",
                )
            )

        # --- supplier (never created, never merged)
        matches = suppliers_by_norm.get(key[1], [])
        if len(matches) == 1:
            supplier_snap = matches[0]
            if supplier_snap.status is SupplierStatus.BLOCKED:
                issues.append(
                    _issue(
                        "SUPPLIER_BLOCKED",
                        f"supplier {supplier_snap.name} is blocked",
                        "supplier_name",
                    )
                )
            elif supplier_snap.status is not SupplierStatus.APPROVED:
                issues.append(
                    _issue(
                        "SUPPLIER_NOT_APPROVED",
                        f"supplier {supplier_snap.name} is {supplier_snap.status.value}; the "
                        "quotation will be flagged in comparisons",
                        "supplier_name",
                        "warning",
                    )
                )
        elif matches:
            issues.append(
                _issue(
                    "SUPPLIER_AMBIGUOUS",
                    f"'{raw_supplier}' matches several suppliers; imports never choose one",
                    "supplier_name",
                )
            )
        else:
            similar = _similar(key[1], snapshot.suppliers)
            issues.append(
                _issue(
                    "SUPPLIER_NOT_FOUND",
                    f"'{raw_supplier}' is not an existing supplier; imports never create or "
                    "merge suppliers"
                    + (f". Similar existing suppliers: {', '.join(similar)}" if similar else ""),
                    "supplier_name",
                )
            )

        # --- commercial content (same rules as manual entry)
        if len(good) == len(members):
            content = _content(good, members, issues, row_issues)
        if content is not None and inquiry_snap is not None:
            try:
                draft = build_revision(
                    content, inquiry_snap.lines, today=today, source={"kind": "import"}
                )
            except QuotationRuleError as exc:
                issues.append(_issue(exc.code, exc.message, exc.field))
                content = None
            else:
                draft_total, draft_sha = draft.total_amount, draft.fingerprint()
                issues.extend(_content_warnings(content, draft.valid_until, today, inquiry_snap))

        # --- existing quotation / duplicates
        pair_ok = inquiry_snap is not None and supplier_snap is not None
        if pair_ok:
            assert inquiry_snap is not None and supplier_snap is not None
            pair = (inquiry_snap.id, supplier_snap.id)
            existing = quote_by_pair.get(pair)
            ref_key = (supplier_snap.id, raw_reference.casefold())
            if pair in planned_pairs:
                issues.append(
                    _issue(
                        "DUPLICATE_QUOTATION_IN_FILE",
                        "this file already contains a quotation from this supplier for this "
                        "request under another reference",
                    )
                )
            elif existing is None:
                owner = ref_owner.get(ref_key) or planned_refs.get(ref_key)
                if owner is not None:
                    issues.append(
                        _issue(
                            "REFERENCE_IN_USE",
                            f"reference '{raw_reference}' is already used by this supplier on "
                            "another request",
                            "quotation_reference",
                        )
                    )
            elif (existing.reference or "").casefold() != raw_reference.casefold():
                issues.append(
                    _issue(
                        "REFERENCE_MISMATCH",
                        f"this supplier already has quotation "
                        f"'{existing.reference or '(no reference)'}' for this request; a revision "
                        "must carry the same reference",
                        "quotation_reference",
                    )
                )
            elif existing.status not in _REVISABLE:
                issues.append(
                    _issue(
                        "QUOTATION_NOT_REVISABLE",
                        f"the existing quotation is {existing.status.value} and cannot be revised",
                    )
                )

        errors = any(i.severity == "error" for i in issues)
        if not errors and content is not None and draft_sha is not None:
            if existing is None:
                action = "create"
            elif draft_sha == existing.latest_fingerprint:
                action = "unchanged"
                issues.append(
                    _issue(
                        "UNCHANGED",
                        f"identical to revision {existing.latest_revision}; nothing to import",
                        None,
                        "warning",
                    )
                )
            else:
                action = "revise"
                previous_total = str(existing.latest_total)
                previous_currency = existing.latest_currency
                issues.append(
                    _issue(
                        "REVISES_EXISTING",
                        f"will add revision {existing.latest_revision + 1}; revision "
                        f"{existing.latest_revision} is kept",
                        None,
                        "warning",
                    )
                )
            if action in ("create", "revise"):
                assert pair_ok and inquiry_snap is not None and supplier_snap is not None
                planned_pairs.add((inquiry_snap.id, supplier_snap.id))
                planned_refs[(supplier_snap.id, raw_reference.casefold())] = inquiry_snap.id
        if action == "rejected" or errors:
            action, status = "rejected", "rejected"
            content = None
        elif action == "unchanged":
            status = "skipped"
        elif action == "revise" or any(i.severity == "warning" for i in issues):
            status = "review"
        else:
            status = "accepted"

        groups.append(
            GroupPlan(
                index=index,
                inquiry_reference=raw_inquiry,
                supplier_name=supplier_snap.name if supplier_snap else raw_supplier,
                quotation_reference=raw_reference,
                action=action,
                status=status,
                inquiry_id=inquiry_snap.id if inquiry_snap else None,
                supplier_id=supplier_snap.id if supplier_snap else None,
                existing_quote_id=existing.id if existing else None,
                existing_revision=existing.latest_revision if existing else None,
                previous_total=previous_total,
                previous_currency=previous_currency,
                currency=content.currency if content else None,
                total_amount=str(draft_total) if draft_total is not None and content else None,
                line_count=len(content.lines) if content else len(members),
                rows=[m.row for m in members],
                sheet=members[0].sheet,
                content=content.model_dump(mode="json") if content else None,
                content_sha256=draft_sha if content else None,
                issues=issues,
            )
        )

    plans: list[RowPlan] = []
    for res in results:
        gi = row_group.get((res.sheet, res.row))
        group = groups[gi] if gi is not None else None
        issues_here = [*res.issues, *row_issues.get((res.sheet, res.row), [])]
        row_status: GroupStatus = "rejected"
        if res.status != "rejected" and group is not None and group.status != "rejected":
            row_status = group.status
        plans.append(
            RowPlan(
                row=res.row,
                sheet=res.sheet,
                group_index=gi,
                status=row_status,
                issues=issues_here,
            )
        )
    return QuotationImportPlan(groups=groups, rows=plans)


def _content(
    good: list[QuotationRow],
    members: list[QuotationRowResult],
    issues: list[Issue],
    row_issues: dict[tuple[str, int], list[Issue]],
) -> QuotationContent | None:
    header: dict[str, Any] = {}
    for fld in GROUP_FIELDS:
        attr = _HEADER_ATTR[fld]
        values = {getattr(r, attr) for r in good if getattr(r, attr) is not None}
        if len(values) > 1:
            issues.append(
                _issue(
                    "HEADER_CONFLICT",
                    f"rows of one quotation disagree on {fld}: "
                    + ", ".join(sorted(str(v) for v in values)),
                    fld,
                )
            )
        elif values:
            header[fld] = values.pop()
    numbers = [r.line_number for r in good]
    for n in sorted({n for n in numbers if numbers.count(n) > 1}):
        issues.append(
            _issue(
                "DUPLICATE_LINE",
                f"line {n} appears more than once in this quotation",
                "line_number",
            )
        )
    for r, m in zip(good, members, strict=True):
        if r.line_total is not None:
            computed = (r.quantity * r.unit_price).quantize(MONEY_QUANTUM, ROUND_HALF_EVEN)
            if r.line_total != computed:
                msg = f"line total {r.line_total} does not equal quantity x price {computed}"
                row_issues[(m.sheet, m.row)].append(
                    _issue("LINE_TOTAL_MISMATCH", msg, "line_total")
                )
                issues.append(_issue("LINE_TOTAL_MISMATCH", f"row {m.row}: {msg}", "line_total"))
    if "currency" not in header and not any(i.field == "currency" for i in issues):
        issues.append(
            _issue(
                "CURRENCY_MISSING",
                "an explicit currency is required (no default exists)",
                "currency",
            )
        )
    if any(i.severity == "error" for i in issues):
        return None
    try:
        return QuotationContent(
            currency=header["currency"],
            quoted_on=header.get("quoted_on"),
            valid_until=header.get("valid_until"),
            lead_time_days=header.get("lead_time_days"),
            payment_terms=header.get("payment_terms"),
            total_amount=header.get("total_amount"),
            lines=[
                QuotationLineIn(
                    line_number=r.line_number,
                    quantity=r.quantity,
                    unit=r.unit,
                    unit_price=r.unit_price,
                )
                for r in sorted(good, key=lambda x: x.line_number)
            ],
        )
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or None
            issues.append(_issue("CONTENT_INVALID", str(err["msg"]), loc))
        return None


def _content_warnings(
    content: QuotationContent, valid_until: date | None, today: date, inquiry: InquirySnap
) -> list[Issue]:
    found: list[Issue] = []
    if valid_until is not None and valid_until < today:
        found.append(
            _issue(
                "QUOTE_EXPIRED",
                "validity has passed; it will be recorded but cannot be recommended",
                "valid_until",
                "warning",
            )
        )
    gaps = missing_lines([ln.line_number for ln in content.lines], inquiry.lines)
    if gaps:
        found.append(
            _issue(
                "PARTIAL_LINE_COVERAGE",
                f"RFQ line(s) {', '.join(map(str, gaps))} are not quoted; the quotation will be "
                "incomplete in comparisons",
                "lines",
                "warning",
            )
        )
    by_number = {ln.line_number: ln for ln in inquiry.lines}
    if any(ln.quantity != by_number[ln.line_number].quantity for ln in content.lines):
        found.append(
            _issue(
                "QUANTITY_DIFFERS",
                "a quoted quantity differs from the requested quantity",
                "quantity",
                "warning",
            )
        )
    if any(
        ln.unit
        and by_number[ln.line_number].unit
        and ln.unit.casefold() != (by_number[ln.line_number].unit or "").casefold()
        for ln in content.lines
    ):
        found.append(
            _issue(
                "UNIT_DIFFERS",
                "a quoted unit differs from the requested unit",
                "unit",
                "warning",
            )
        )
    return found
