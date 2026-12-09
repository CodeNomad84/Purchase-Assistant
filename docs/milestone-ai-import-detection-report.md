# Milestone report — AI-assisted document detection on `/upload`

The upload page no longer asks the user to map CSV columns by hand. A file is read server-side,
described (kind, type, columns, header provenance, line preview), and the reader confirms or
corrects one thing — the column mapping — before anything is imported. The deterministic reader
answers first and a model is consulted only when one is configured, so the feature works with no
AI provider at all.

## 1. Implemented

- `POST /api/v1/imports/detect` (`src/procurement/api/imports.py`) returns `DocDetection`
  (`src/procurement/schemas/imports.py`): `filename`, `kind`, `sha256`, `size_bytes`,
  `parser_name`/`parser_version`, `doc_type`, `confidence`, `method` (`rules` | `ai`), `reasons`,
  `metadata`, `columns`, `mapping`, `header_row`, `preamble_rows_skipped`, `lines`,
  `lines_truncated`, `counts`, `estimated_total`, `issues`, `text_excerpt`, `ai`.
- The route is declared **before** `/{job_id}` so the literal path always wins.
- Detection is **side-effect free**: it stores nothing, creates no `ImportJob`, no `Product`, and
  no `SourceDocument`; it only writes one `AuditLog` row with `action="import.detected"`.
- File policy is shared with the real upload path (`src/procurement/services/imports/files.py`),
  so `415 UNSUPPORTED_FILE_TYPE`, `413 FILE_TOO_LARGE` and `422 FILE_CONTENT_MISMATCH` behave
  identically, and `VIEWER` is refused with `403` like every other mutating import call.
- One parser factory (`src/procurement/legacy/parsers/factory.py`) now decides which reader opens
  a kind: CSV, XLSX, XLS (new, `xlrd`), DOCX (new, `python-docx`), PDF, image (no deterministic
  reader → `NoDeterministicParser`). `doc_type` is one of `product_catalog`,
  `supplier_quotation`, `customer_request`, `unknown`.

## 2. Provenance: where a table starts

`ParseResult` gained `header_rows: dict[str, int]` (1-based physical row of each table's header,
when it was detected), `preamble_rows_skipped` and a bounded, layout-preserving `text_sample`
(`src/procurement/legacy/parsers/base.py`). Detection exposes them as `header_row` and
`preamble_rows_skipped`, so the preview says "the header is on row 5, rows 1-4 are the preamble"
instead of guessing.

Header detection lives in `src/procurement/legacy/parsers/header.py` and is *opt-in* through a
`header_score` callable: without it a tabular file's first non-empty row is the header (the
historical behaviour, so catalog previews stay byte-identical); with it a title/address block
above the table is not turned into column names. `parse_file`
(`src/procurement/services/imports/service.py`) passes the catalog scorer for PDFs even in the
catalog flow, because a PDF table is only found when its first row is recognised as a header —
that behaviour predates this milestone and is preserved deliberately.

The CSV reader's version was bumped to `1.1.0` because its output can now differ (preamble
skipping), and `tests/integration/test_legacy_import.py` asserts the new version on the stored
`SourceDocument`.

## 3. Titles are positional, not schema-based

`read_metadata` (`src/procurement/services/imports/detect.py`) reads only explicitly labelled
values (`title`, `document_number`, `document_date`, `supplier_name`, `customer_name`,
`currency`); a bare number never becomes a date and an unrecognised line never becomes a document
number. `title` is the first **prose** line above the table: the parsers' own `[Lines r2]` prefix
is stripped first, and a rendered row (`" | "`) or a line with three or more comma/semicolon/tab
cells latches `table_started`, so a header row or a data row can never become the title. One comma
stays prose, so `Quotation No. 7, dated 2026-01-04` is a title.

## 4. AI is optional and always disclosed

`method` and `ai.outcome` say who answered. With no key (`ai_configured` false) the response is
`method="rules"`, `ai.outcome="not_configured"`. An image with no vision model returns
`issues=["IMAGE_REQUIRES_VISION"]` and creates nothing — the message tells the user to upload the
CSV/XLSX/PDF export instead. A configured model may only *fill gaps*: `merge_ai` keeps every value
the deterministic pass already established, and the trace records what was asked and what came
back.

## 5. Frontend

`frontend/src/app/upload/page.tsx` posts the chosen file to the detect endpoint, then shows the
`method` badge (rules/AI), the confidence, the detected type, format/size/parser/provenance, the
document metadata, the header row and the skipped preamble rows, a scrollable line preview with
the price column, the mined column mapping (editable before import), the issues, and a
per-row low-confidence hint (`upload.detect.lowConfidence`). The `upload.detect.*` keys exist in
both `messages.ts` and `messages.fa.ts`; `node --test tests/i18n.test.mjs` (13 tests) enforces
parity.

## 6. Tests

- Unit: `tests/unit/test_detect.py` (classification, column mining, metadata incl.
  `test_title_is_prose_above_the_table_and_never_a_row` and
  `test_sample_location_prefixes_do_not_hide_printed_labels`), `tests/unit/test_parsers.py`
  (CSV / XLSX / XLS / DOCX / PDF readers and header provenance).
- Integration (`tests/integration/test_imports.py`): detection happy path (kind, `doc_type`,
  `method="rules"`, `ai is None`, counts, `header_row=1`, `preamble_rows_skipped=0`, mapping,
  sha256, `text_excerpt`, **no** `ImportJob`/`Product` rows created,
  `AuditLog.action == "import.detected"`), file-policy parity (`415`/`413`/`422`), `403` for
  `VIEWER`, and an image (`PNG_1PX`) yielding `kind="image"`,
  `issues == ["IMAGE_REQUIRES_VISION"]`, `ai.outcome == "not_configured"`.
- Fixtures for every reader live in `tests/fixtures/builders.py` (xlwt writes the legacy `.xls`,
  reportlab the PDF, python-docx the DOCX).

## 7. Verification (this working tree)

| check | command | result |
| --- | --- | --- |
| lint | `.venv/bin/ruff check --no-cache src tests` | All checks passed |
| types | `.venv/bin/mypy src` | Success: no issues found in 149 source files |
| lock | `uv lock --check` | Resolved 60 packages — lock up to date |
| unit | `pytest tests/unit` | 406 passed |
| integration, import flows | `pytest tests/integration/test_imports.py test_quotation_imports.py test_upload_security.py test_legacy_import.py` | 114 passed |
| integration, whole suite | `pytest tests/integration --ignore=tests/integration/test_clamd_real.py` | 415 passed, 1 failed (see §7.1) |
| frontend types | `tsc --noEmit` | exit 0 |
| frontend i18n | `node --test tests/i18n.test.mjs` | 13 passed |

### 7.1 What the full suite found (fixed)

- `test_sales_request_items.py::test_only_draft_requests_take_files_and_only_readable_formats`
  expected `415` for a `.pdf` request file, but `REQUEST_ITEM_KINDS` had come to include
  `FileKind.PDF`, so the upload reached the parser and answered `422` instead. Quotation imports
  already refuse PDF with `415` (`test_quotation_imports.py::test_pdf_and_unknown_types_are_refused`),
  so the request-items list was narrowed to CSV / XLSX / XLS / DOCX, the error message and the
  upload hint were corrected, and `accept` in `RequestItemsSection.tsx` now lists the same four
  formats. Re-run: 9 passed (`test_sales_request_items.py` + `test_request_items.py`).
- `test_legacy_import.py` still asserted `parser_version == "1.0.0"`; the CSV reader now reports
  `1.1.0` because header-row detection can change its output. The assertion was updated to the new
  version (the version bump is what makes stored provenance unambiguous).

## 8. Impact on a running development setup — action needed

- `uv sync --group dev` (new runtime deps `python-docx`, `xlrd`; dev-only `xlwt` for fixtures).
- Rebuild the API image (new endpoint and readers) and the frontend image (new upload page). On a
  2-core/4 GB host build them one at a time — the Next production build is the memory peak.
- No migration: detection stores nothing.

## 9. Known limitations

- An image is only *classified*, never extracted, unless `AI_VISION_MODEL` is set. See
  `docs/milestone-ai-import-detect-commit-report.md` for the follow-up milestone, where a scan is
  rendered page by page, read by the vision model and committed from an editable grid.
- `estimated_total` is a preview taken from the amounts the document itself prints; the
  authoritative total is recomputed by the import pipeline after confirmation.
- PDF header detection still depends on the catalog vocabulary: a PDF table whose first row has no
  recognised column is reported with `column_N` headers and `TABLE_HEADER_NOT_FOUND`.
- Detection reads at most the first rows of a file (`DEFAULT_SCAN_ROWS`) to stay fast on large
  uploads; `lines_truncated` says when the preview was cut.
