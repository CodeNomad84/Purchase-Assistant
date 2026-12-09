"""Header-row detection, shared by every tabular parser.

Real supplier and customer documents are not tidy: a title, an address block or "Quotation No:"
lines usually sit above the table. Reading the first non-empty row as the header silently turns
such a document into one empty column, so the smart import path injects a *scorer* (the number of
columns a row's cells are recognised as, see ``services.imports.smart_mapping``) and the parsers
scan a small window of rows for the best header instead.

Without a scorer the behaviour is unchanged (first non-empty row is the header), so the legacy
pipeline and its fixtures keep working exactly as before.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final

from procurement.legacy.columns import unique_headers

HeaderScore = Callable[[Sequence[str]], int]
DEFAULT_SCAN_ROWS = 10
# The separator between a group cell and the column name below it. It is ours, not the document's:
# ``services.imports.mapping`` relies on it to look through a group prefix.
GROUP_JOIN: Final = " \u2014 "
# A cell that is only digits/punctuation ("1200", "0.12", "2026-03-01"): data, never a column name.
_NUMERIC_CELL: Final = re.compile(r"^[\d\s.,:/\-+()]+$")


@dataclass(frozen=True)
class SourceRow:
    """One non-empty physical row: 1-based row number, its text cells and their cell kinds."""

    row: int
    cells: Sequence[str | None]
    kinds: Sequence[str] = field(default_factory=list)


@dataclass(frozen=True)
class HeaderPick:
    index: int
    recognised: bool
    # How many physical rows the header occupies: 2 when two rows only make sense read together.
    span: int = 1


def _labels(cells: Sequence[str | None]) -> list[str]:
    return [cell for cell in cells if cell is not None]


def looks_like_data(cells: Sequence[str | None]) -> bool:
    """True when a row holds a numeric cell: then it is a data row, not a second header row."""
    return any(
        cell is not None and _NUMERIC_CELL.match(cell.strip()) and any(c.isdigit() for c in cell)
        for cell in cells
    )


def merge_header_cells(
    top: Sequence[str | None], bottom: Sequence[str | None]
) -> list[str]:
    """One label per column for a grouped header: the group cell qualified by the cell below it.

    Word repeats a merged cell's text for every column it spans, so ``Specs | Specs`` over ``Model |
    Length`` becomes ``Specs — Model | Specs — Length``; an empty cell contributes nothing and a
    repeated group text is not duplicated.
    """
    labels: list[str] = []
    for index in range(max(len(top), len(bottom))):
        parts: list[str] = []
        for cells in (top, bottom):
            value = cells[index] if index < len(cells) else None
            text = " ".join((value or "").split())
            if text and text not in parts:
                parts.append(text)
        labels.append(GROUP_JOIN.join(parts))
    return labels


def pick_header(rows: Sequence[SourceRow], score: HeaderScore) -> HeaderPick:
    """Best-scoring row of the window (first wins on a tie).

    Two consecutive rows that *both* look like headers are read as one header, because real
    documents group their columns (``Specifications`` above ``Model | Length``) and Word repeats a
    merged cell's text for every column it spans. The pair is only used when neither row alone is a
    better header and the row below is itself header-like (two or more recognised labels), so a data
    row - which has none - can never be swallowed into the header.

    ``recognised`` is False when no row scored at all: the first row is then used as the header
    (so nothing is silently dropped) and the caller reports it instead of pretending it matched.
    """
    best = HeaderPick(0, False)
    best_score = -1
    for index, row in enumerate(rows):
        value = score(_labels(row.cells))
        if value > best_score:
            best, best_score = HeaderPick(index, value > 0), value
    for index in range(len(rows) - 1):
        above = score(_labels(rows[index].cells))
        following = score(_labels(rows[index + 1].cells))
        if above == 0 or following < 2 or looks_like_data(rows[index + 1].cells):
            continue  # a title above a header, or a header above data: not one grouped header
        merged = [
            label
            for label in merge_header_cells(rows[index].cells, rows[index + 1].cells)
            if label
        ]
        value = score(merged)
        if value < max(above, following, best_score):
            continue  # the pair must be at least as recognisable as either row on its own
        best, best_score = HeaderPick(index, True, span=2), value
    return best


class RowBuffer:
    """Collect rows until a header row is identified, then emit the data rows after it.

    Feed every non-empty row in file order; the returned rows (possibly none, while buffering) are
    the data rows to emit. ``remaining()`` flushes a table shorter than the scan window.
    """

    def __init__(
        self, score: HeaderScore | None = None, scan_rows: int = DEFAULT_SCAN_ROWS
    ) -> None:
        self._score = score
        self._scan_rows = max(1, scan_rows)
        self._pending: list[SourceRow] = []
        self.header: list[str] | None = None
        # 1-based physical row number of the chosen header row (None until resolved).
        self.header_row: int | None = None
        self.recognised = True
        self.preamble_rows = 0

    @property
    def resolved(self) -> bool:
        return self.header is not None

    def feed(self, row: SourceRow) -> list[SourceRow]:
        if self.header is not None:
            return [row]
        self._pending.append(row)
        if len(self._pending) < self._scan_rows:
            return []
        return self._resolve()

    def remaining(self) -> list[SourceRow]:
        return [] if self.header is not None else self._resolve()

    def _resolve(self) -> list[SourceRow]:
        rows, self._pending = self._pending, []
        if not rows:
            return []
        if self._score is None:
            index, recognised, span = 0, True, 1
        else:
            picked = pick_header(rows, self._score)
            index, recognised, span = picked.index, picked.recognised, picked.span
        if span > 1 and index + 1 < len(rows):
            header_cells: Sequence[str | None] = merge_header_cells(
                rows[index].cells, rows[index + 1].cells
            )
        else:
            header_cells, span = rows[index].cells, 1
        self.header = unique_headers(header_cells)
        self.header_row = rows[index].row
        self.recognised = recognised
        self.preamble_rows = index
        return rows[index + span :]
