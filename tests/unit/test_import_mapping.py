"""Header vocabulary and grouped-header tests.

Real supplier documents label the same column in many ways, and Word/Excel headers are often two
rows deep with merged cells. These tests pin the deterministic answers: a header either maps to one
canonical field, or it is reported as unmapped/ambiguous - never guessed.
"""

from procurement.legacy.columns import normalize_header
from procurement.legacy.parsers.header import (
    GROUP_JOIN,
    SourceRow,
    merge_header_cells,
    pick_header,
)
from procurement.services.imports.mapping import (
    _ALIAS_TO_FIELD,
    _ALIASES,
    auto_map,
    header_score,
)

DATA = SourceRow(3, ["Hex bolt M8x40", "FX-HB-1", "M8", "1200"])


def test_no_alias_is_claimed_by_two_fields() -> None:
    """The alias table is a lookup; a duplicate key would silently pick one field."""
    seen: dict[str, str] = {}
    for field, aliases in _ALIASES.items():
        for alias in aliases:
            key = normalize_header(alias)
            assert seen.setdefault(key, field) == field, f"'{alias}' is in {field} and {seen[key]}"
    assert len(_ALIAS_TO_FIELD) == len(seen)


def test_the_headers_real_documents_print_are_recognised() -> None:
    fields, ambiguous = auto_map(
        ["Subject", "شرح کالا", "(Total) Qty", "Part No.", "کد", "Maker / Brand", "Unit"]
    )
    # Two name columns and two code columns: each field is ambiguous, so nothing is mapped.
    assert ambiguous["name"] == ["Subject", "شرح کالا"]
    assert ambiguous["product_code"] == ["Part No.", "کد"]
    assert fields["quantity"] == "(Total) Qty"  # the parentheses are not part of the word
    assert fields["manufacturer"] == "Maker / Brand"
    assert fields["unit_of_measure"] == "Unit"


def test_a_group_prefix_from_a_two_row_header_is_looked_through() -> None:
    fields, _ = auto_map([f"Specifications{GROUP_JOIN}Model", f"Specifications{GROUP_JOIN}Qty"])
    assert fields == {"model": f"Specifications{GROUP_JOIN}Model", "quantity": f"Specifications{GROUP_JOIN}Qty"}


def test_an_unknown_header_stays_unmapped() -> None:
    fields, ambiguous = auto_map(["Notes", "Incoterm", "Remarks"])
    assert fields == {} and ambiguous == {}
    assert header_score(["Notes"]) == 0


def test_a_grouped_header_becomes_one_row_of_qualified_labels() -> None:
    top = ["Item", None, "Specifications", "Specifications"]
    bottom = ["Name", "Code", "Model", "Part No."]
    assert merge_header_cells(top, bottom) == [
        f"Item{GROUP_JOIN}Name",
        "Code",
        f"Specifications{GROUP_JOIN}Model",
        f"Specifications{GROUP_JOIN}Part No.",
    ]


def test_a_repeated_merged_cell_is_not_duplicated() -> None:
    # Word repeats a merged cell's text for every column it spans.
    assert merge_header_cells(["Specs", "Specs"], ["Specs", "Specs"]) == ["Specs", "Specs"]


def test_two_header_rows_are_read_as_one_header() -> None:
    rows = [
        SourceRow(1, ["Item", None, "Specifications", "Specifications"]),
        SourceRow(2, ["Name", "Code", "Model", "Part No."]),
        DATA,
    ]
    pick = pick_header(rows, header_score)
    assert (pick.index, pick.span, pick.recognised) == (0, 2, True)


def test_a_title_row_is_not_merged_with_the_header() -> None:
    rows = [
        SourceRow(1, ["Price list 2026"]),
        SourceRow(2, ["Description", "Qty", "Unit Price"]),
        DATA,
    ]
    pick = pick_header(rows, header_score)
    assert (pick.index, pick.span) == (1, 1)


def test_a_data_row_is_never_swallowed_into_the_header() -> None:
    rows = [SourceRow(1, ["Description", "Qty"]), SourceRow(2, ["Hex bolt", "1200"])]
    pick = pick_header(rows, header_score)
    assert (pick.index, pick.span) == (0, 1)
