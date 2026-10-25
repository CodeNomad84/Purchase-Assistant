# Test fixtures

* `legacy_lines.csv` - 6 rows: 3 valid, 3 that must be quarantined (missing quantity, price
  without currency, ambiguous day/month date). Static, committed file.
* XLSX and PDF fixtures are generated at test time by `builders.py` so no opaque binaries are
  committed:
  * text PDF: a ReportLab table with grid lines (has a text layer; parsed deterministically);
  * **OCR-required fixture**: a PDF whose only content is a raster image of text. It has no text
    layer, so the parser must report `ocr_required` and produce no records. An `OcrProvider`
    test double (a boundary double, not a database double) covers the configured-OCR path.
