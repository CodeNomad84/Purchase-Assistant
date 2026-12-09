# Milestone report — scanning, correcting and committing a document on `/upload`

The upload page used to stop at a *reading*: a scanned PDF answered `"No OCR provider is configured"`,
a photo could only be classified, and nothing a reader saw could be corrected. This milestone closes
that loop. A file with no text layer now has its first pages rendered and read by `AI_VISION_MODEL`,
every value the reader produced is editable in place, and the edited rows are committed through the
same normaliser, planner and provenance code as a CSV import.

## 1. Implemented

- **A scan is drawn, not guessed.** `detect.render_pdf_pages` (`src/procurement/services/imports/detect.py`)
  renders up to `MAX_VISION_PAGES = 5` pages at 150 DPI to JPEG (`pdfplumber`/`pypdfium2`, bounded to
  2 MB per page) on the worker thread. `detect_document` decides "scanned" from the parse result
  (`reading.failed or not reading.text.strip()` for a PDF), so a text-layer PDF is still parsed
  deterministically and never shipped to a model as pixels.
- **One call can carry the whole document.** `_ai_read` takes `images: Sequence[bytes]`, labels the
  media type by sniffing the bytes (PNG/JPEG/WebP) and switches to `AI_VISION_MODEL` whenever
  images are attached. The prompt says how many pages are attached (`_attached_note`), so the model
  is never told to read text that is not there.
- **The schema covers the whole line, still strictly.** `AiReading` gained `items: list[AiItem]`
  with `row_no, product_name, technical_spec, maker_brand, part_number, quantity, unit, unit_price,
  total_price, currency`; both models keep `extra="forbid"`, and a JSON number in a text field is
  stringified without interpretation (`_cell_text`). `PROMPT_VERSION`/`SCHEMA_VERSION` are now
  `smart-detect/2` and `smart-detect-schema/2`.
- **Line items from a model only when there is no table.** `merge_ai` accepts the model's rows only
  when the deterministic pass read none (`elif items:` records the refusal as a reason). A table that
  can be parsed is still the authority.
- **`POST /api/v1/imports/detect/commit`** (`src/procurement/api/imports.py`) takes the reviewed file
  plus `payload` (a JSON form field: `sha256`, `lines[]`, `acknowledge_skipped`). It is declared
  before `/{job_id}`, needs `catalog.import`, and returns the confirmed `ImportJobOut`.
- **The edited rows are just another parse.** `services/imports/reviewed.py` maps `DetectionLineIn`
  onto one synthetic table (`parse_reviewed`) and reuses `normalize_row` → `plan_import` →
  `_commit_plan`. `ImportService.commit_reviewed` re-uploads the file, refuses it when its SHA-256
  differs from the one the rows were read from, and writes `processing.method = "reviewed rows"`.

## 2. Money is recomputed, never a reading

`reviewed.reconcile_total` is the single place a line total is decided:

- `quantity x unit_price` is computed with `Decimal` and quantized to the pipeline's 4-place money
  scale (`parse_quantity`/`parse_price` are the row pipeline's own parsers);
- a printed total that disagrees is **reported** (`TOTAL_MISMATCH` warning on the row, and
  `AI_ITEM_TOTAL_MISMATCH` for a model reading) and the recomputed amount is what is stored;
- when the inputs are unreadable the printed total is kept untouched, and the row is rejected or
  flagged by the normaliser rather than "repaired";
- a row whose name, quantity, price or currency is missing is marked `needs_review`, which
  `DocDetection.counts["needs_review"]` now counts.

Nothing is invented: a blank cell stays blank, so a priced row without a supplier or a row without a
name is rejected by the same rules a spreadsheet row would hit. That is also why the review grid
prefills the supplier and the currency from the document's *printed header* (`metadata`) and lets the
reviewer change them - the header is evidence, not a guess.

## 3. Reading headers that real documents print

`services/imports/mapping.py` gained the variants that appear in practice (`Subject`/`شرح کالا` →
`name`, `(Total) Qty`/`تعداد کل` → `quantity`, `Part No.`/`کد` → `product_code`, `Maker / Brand` →
`manufacturer`, `Specifications` → `description`) and `_lookup` resolves two documented shapes on top
of the exact alias: a parenthesised qualifier (`(Total) Qty` → `total qty`) and a group prefix
(`Specifications — Model` → `model`).

Grouped headers are flattened where they are read. `legacy/parsers/header.py` now merges two
consecutive header-like rows into one (`merge_header_cells`, `HeaderPick.span`), joining a group cell
with the column name below it by `GROUP_JOIN` and skipping the second row as header rather than
importing it as an item. The pair is only used when both rows look like headers (`above > 0`,
`following >= 2`) and the row below holds no numeric cell - a data row can never be swallowed into
the header, and a title above a header is still just a preamble.

## 4. Provenance: the client cannot claim a reader

`ImportService._detection_provenance` reads the `import.detected` audit row for the file's SHA-256
(written by `detect`) and takes `method`, `ai_model`, `ai_outcome`, `prompt_version` and
`schema_version` from it. The reviewed commit therefore records what actually read the file:
`ProcessingInfo.llm_used` is true only when that audit row says the model's answer was accepted, and
`import.confirmed` carries `source: "reviewed_rows"`, `rows_reviewed`, `sha256` and the model trace.
A request body cannot assert AI provenance, because it is never asked for one.

`SourceDocument.parser_name`/`status` are left as the reader left them (`_apply_analysis(...,
document=False)`), so the file's provenance still names `legacy-pdf-text` (or nothing, for an image)
instead of pretending a parser produced the reviewed rows.

## 5. Frontend

`frontend/src/app/upload/page.tsx` now renders an **editable** grid instead of a read-only preview:
one `<input>` per cell (`min-h-[40px]` for touch, `inputMode="decimal"` for quantity and price,
`dir="auto"` for Persian/Arabic), a delete button per row, an "add a row" button, and live per-line
and total amounts computed with the quotation form's exact `lineTotal`/`sumAmounts` helpers. A
`needs_review` row shows the "check this row" badge until the reviewer edits it.

"Import these rows" posts the file and the edited payload to `/api/v1/imports/detect/commit`. When
the server answers `409 IMPORT_INVALID_STATE` (some rows cannot be imported) the message is shown and
an acknowledgement checkbox appears, so "skip them and import the rest" is an explicit choice. The
old column-mapping preview ("Continue to import this file") is only offered when the file actually
had a parseable table. `upload.detect.review.*` and four issue labels exist in both `messages.ts` and
`messages.fa.ts`.

## 6. Tests

- `tests/unit/test_reviewed_import.py` (new, 15): recomputed totals win over printed ones, unreadable
  inputs keep the printed total, one record per reviewed row, `TOTAL_MISMATCH` is a warning and sets
  `parsed_with_errors`, blank cells become `None`, JSON numbers are stringified, unknown keys are
  refused, and the reviewed row is run through `normalize_row` (accepted, missing name, missing
  supplier). The reviewed mapping is checked against `FIELD_LABELS`.
- `tests/unit/test_import_mapping.py` (new, 9): no alias is claimed by two fields, the headers real
  documents print are recognised, a group prefix is looked through, unknown headers stay unmapped, and
  `pick_header` picks `span=2` only for grouped headers - never for a title row or a data row.
- `tests/unit/test_detect.py` (+9): a scanned PDF is rendered to JPEG and read by the vision model
  (and the `OCR_REQUIRED` error becomes `SCANNED_PDF_READ_BY_VISION`); without a vision model nothing
  is sent; `render_pdf_pages` returns page images; model items are recomputed and flagged; model items
  never override a parsed table; `AiItem` refuses unknown keys and stringifies numbers; the prompt
  itself renders and says how many pages are attached.
- `tests/unit/test_parsers.py` (+1): a grouped Word header is flattened into one column row.
- `tests/integration/test_imports.py` (+5): reviewed rows commit end-to-end (product + quotation, the
  recomputed total in `raw_fields`, `processing.method = "reviewed rows"`, a second commit refused with
  "nothing new"), a SHA-256 mismatch is `422`, an unimportable row needs acknowledgement (`409` then
  `201`), the permission check (`403`), a malformed payload (`422 VALIDATION_FAILED`), and the reader
  is taken from the audit trail (`llm_used` true, `ai_model` in the confirmed audit).

## 7. Verification (this working tree)

| check | command | result |
| --- | --- | --- |
| lint | `.venv/bin/ruff check --no-cache src tests` | All checks passed |
| types | `.venv/bin/mypy src` | Success: no issues found in 150 source files |
| unit | `pytest tests/unit` | 439 passed (was 406) |
| integration, import flows | `pytest tests/integration/test_imports.py test_quotation_imports.py test_upload_security.py test_legacy_import.py` | 120 passed (was 114) |
| integration, administration | `pytest tests/integration/test_administration.py` | 28 passed |
| integration, request items | `pytest tests/integration/test_sales_request_items.py` | 3 passed |
| frontend types | `tsc --noEmit` | exit 0 |
| frontend lint | `eslint src/app/upload/page.tsx src/lib/{api,messages,messages.fa}.ts` | no findings |
| frontend unit | `node --test tests/i18n.test.mjs tests/decimal.test.mjs` | 16 passed |

The backend suites need `TEST_DATABASE_ADMIN_URL` (see `.env.example`); on this host they were run
against the throw-away `tf-test-pg` container, which is only started for a test run and stopped
afterwards:

```bash
docker start tf-test-pg
TEST_DATABASE_ADMIN_URL='postgresql+asyncpg://procurement:test@127.0.0.1:55432/procurement' \
  .venv/bin/python -m pytest tests/integration/test_imports.py -q
docker stop tf-test-pg
```

### 7.1 Why the whole integration suite is not in the table

A full `pytest tests/integration` run on this 2-core/4 GB host needs roughly three hours (28
administration tests alone took 13 minutes), so it was started, watched to 34 %, and abandoned. Its
single failure was `test_platform_cli_bootstraps_a_local_password_once` - a password/CLI test that
has nothing to do with imports, and which passes on its own (`1 passed in 23.52s`) and inside the
whole `test_administration.py` file (`28 passed`). It was run while `mypy`, `eslint` and `tsc` were
also running, i.e. it was starved of memory, not broken. Everything that touches the import,
document, parser or upload paths is in the table above.

### 7.2 Deployed and checked on the running stack

| step | command | result |
| --- | --- | --- |
| api image | `docker compose -p procurement-production --env-file .env.production -f docker-compose.prod.yml build api` | built |
| api restart | `... up -d --no-deps api` | `Up (healthy)`, `/health` → `{"status":"ok"}` |
| api route | `/app/.venv/bin/python -c "from procurement.api.imports import router; ..."` | `/api/v1/imports/detect` and `/api/v1/imports/detect/commit` present |
| frontend image | `... build frontend` | `✓ Compiled successfully`, 23/23 static pages, types checked by the build |
| frontend restart | `... up -d --no-deps frontend` | `Up (healthy)`, `GET /upload` → `200`, new copy found in `.next/server/chunks/10.js` |

Built one image at a time, as the host requires: the Next production build needed a temporary
3 GB swap file (removed afterwards, `/proc/swaps` is back to the original `/swapfile`).

## 8. Impact on a running development setup — action needed

- No new dependency: page rendering uses `pdfplumber`/`pypdfium2`/`pillow`, all already pinned by
  `pdfplumber>=0.11`; `pyproject.toml`/`uv.lock` are unchanged.
- **`AI_VISION_MODEL` is empty in `.env.production`** (`AI_API_BASE=https://api.deepseek.com`, which
  has no multimodal model). The scan path is therefore wired but *inactive* on the deployed stack: a
  scan still uploads, still reports `IMAGE_REQUIRES_VISION`/`OCR_REQUIRED`, and can be completed by
  typing the rows in, but nothing is transcribed until a multimodal endpoint and model are set:
  `AI_VISION_MODEL=<model>` + `AI_API_BASE`/`AI_API_KEY` for a provider that accepts `image_url`
  parts. Then recreate the API (`... up -d --no-deps api`). Verified by reading the container's
  settings, not by calling the provider.
- Both images were rebuilt and restarted on this host (see §7.2); no migration is involved - the
  reviewed commit writes the existing `import_jobs`, `source_documents`, `products`,
  `supplier_products`, `historical_quotes` and `audit_logs` tables only.
- `docs/DEPLOYMENT-PRODUCTION.md` §2 still says line items always come from the deterministic parser;
  that is now true only for files with a text layer.

## 9. Known limitations

- The vision path reads at most `MAX_VISION_PAGES = 5` pages; a longer scan is not summarised, and
  the count of pages actually read is only visible in the `SCANNED_PDF_READ_BY_VISION` warning
  (not yet in `DocDetection` as its own field).
- A scanned PDF is recognised by "the text layer is empty / the reader said it needs OCR". A mostly
  text PDF with one image-only page keeps its deterministic table and the image page is not rendered.
- Model items are taken only when the deterministic pass read *no* table, so a corrupt-but-parseable
  table still wins over a good transcription; the reviewer sees the table's rows and the reason says
  the model's rows were not used.
- `quantity x unit price` is recomputed but a *per-line discount* or tax printed in the document is
  not modelled: such a total will legitimately disagree and is flagged for review rather than
  stored.
- The reviewed commit needs the supplier to already exist in the catalog (imports never create
  suppliers). The grid prefills it from the printed header; an unknown supplier is reported as
  `SUPPLIER_UNRESOLVED`/`SUPPLIER_MISSING` and the row is refused unless the reviewer acknowledges
  skipping it.
- Two-row header flattening is a heuristic bounded by `looks_like_data`: a second header row that
  contains a purely numeric cell (e.g. a header cell reading "1") is treated as data.
