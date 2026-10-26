# Quotation import — canonical template

Quotations enter the platform two ways — manual entry and CSV/XLSX import — and **both go through
the same validation and persistence service** (`QuotationService`). Quotations are commercial
offers on a specific request (RFQ); they are *not* the historical product-price import
(`HistoricalQuote`), which feeds price history only.

Download the template from the app (Quotations → Import → "Download template") or
`GET /api/v1/quotation-imports/template`. Requires the `quote.manage` permission.

## Layout: one row per quoted line

| Column | Required | Meaning |
|---|---|---|
| `inquiry_reference` | yes | Reference of an **existing** request in your organization (exact match, case/space-insensitive) |
| `supplier_name` | yes | Name of an **existing** supplier (exact normalized match). Imports never create or merge suppliers |
| `quotation_reference` | yes | The supplier's own quotation number. Immutable once stored |
| `quotation_date` | no | Date printed on the quotation (ISO `YYYY-MM-DD`, or unambiguous day-first/month-first) |
| `valid_until` | no | Last day the offer is valid |
| `currency` | yes (per quotation) | ISO 4217 code. There is no default currency and no conversion |
| `payment_terms` | no | Free text exactly as the supplier stated it |
| `lead_time_days` | no | Whole days |
| `total_amount` | no | Cross-check: if given it must equal the sum of the line totals |
| `line_number` | yes | Line number of the **request** being quoted |
| `quantity` | yes | Quoted quantity (> 0, up to 6 decimals) |
| `unit` | no | Quoted unit (aliases such as `pieces` → `PCS` are normalized) |
| `unit_price` | yes | Unit price (>= 0, up to 4 decimals; more precision is rejected, never rounded) |
| `line_total` | no | Cross-check: if given it must equal quantity × unit price (rounded half-even to 4 places) |

Rows with the same (`inquiry_reference`, `supplier_name`, `quotation_reference`) are one
quotation. Header-level columns (`quotation_date`, `valid_until`, `currency`, `payment_terms`,
`lead_time_days`, `total_amount`) may be filled on the first row only; non-empty values within a
quotation must agree. Persian/Arabic digits and Persian headers are recognised; Jalali dates are
**not** converted (supply Gregorian dates); an amount labelled Toman is rejected rather than
converted.

## Other layouts

Header recognition uses an alias table (e.g. `Vendor`, `Offer No`, `Delivery days`). A header that
matches several columns is left unmapped for you to choose; any column can be mapped manually in
the preview. Supplier-specific layouts are added later as further aliases or mapping profiles that
target the same canonical fields.

## What happens

1. **Upload** — size/type limits, signature check and malware scan, then private storage. Nothing
   is written to quotation tables.
2. **Preview** — every quotation is classified: *create*, *revise* (same reference, changed terms),
   *unchanged* (skipped), or *rejected* with row- and quotation-level reasons. A quotation with any
   invalid row is rejected as a whole. Warnings (supplier not approved, expired, quantity/unit
   differs, RFQ lines not quoted) are shown, not hidden.
3. **Confirm** — explicit, bound to the preview fingerprint (a changed file, supplier, request or
   existing quotation makes the preview stale), all-or-nothing, and idempotent. Rejected rows and
   revisions of existing quotations each need an extra acknowledgement.

Re-uploading a file whose content was already confirmed returns the confirmed import. Re-sending
the same quotation in a different file is detected as *unchanged* by content. The original file and
every original row's values are retained (`QuoteRevision.source_document_id`,
`payload.source`).

PDF quotations are not extracted in this milestone: enter them manually.
