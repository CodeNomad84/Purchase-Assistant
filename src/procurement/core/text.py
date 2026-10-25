import re
import unicodedata

_WS = re.compile(r"\s+")

# Persian (U+06F0..) and Arabic-Indic (U+0660..) digits and their separators -> ASCII.
_DIGIT_TABLE = str.maketrans(
    {
        **{0x06F0 + i: str(i) for i in range(10)},
        **{0x0660 + i: str(i) for i in range(10)},
        0x066B: ".",  # Arabic decimal separator
        0x066C: ",",  # Arabic thousands separator
        0x060C: ",",  # Arabic comma
    }
)
# Arabic letter variants that Persian text uses interchangeably, plus the zero-width non-joiner
# (which people type inconsistently as a space or not at all).
_LETTER_TABLE = str.maketrans(
    {
        0x064A: "\u06cc",  # Arabic yeh -> Persian yeh
        0x0643: "\u06a9",  # Arabic kaf -> Persian keheh
        0x0649: "\u06cc",  # alef maksura -> Persian yeh
        0x06C0: "\u0647",  # heh with yeh above -> heh
    }
)
_JOINER_TABLE = str.maketrans({0x200C: " ", 0x0640: None})  # ZWNJ -> space, tatweel removed


def collapse_whitespace(value: str) -> str:
    return _WS.sub(" ", value).strip()


def ascii_digits(value: str) -> str:
    """Lossless digit/separator conversion; letters are untouched."""
    return value.translate(_DIGIT_TABLE)


def fold_persian_letters(value: str, *, joiners: bool = True) -> str:
    """Unify Arabic/Persian letter variants. ``joiners=False`` keeps ZWNJ/tatweel as typed, for
    matching against stored display text."""
    folded = value.translate(_LETTER_TABLE)
    return folded.translate(_JOINER_TABLE) if joiners else folded


def normalize_name(value: str) -> str:
    """Deterministic comparison key for organization/supplier names (NFKC, casefold, single spaces,
    Persian/Arabic letter and digit variants unified).

    This is an *exact-match* key only. It is never used to merge records automatically.
    """
    folded = ascii_digits(fold_persian_letters(unicodedata.normalize("NFKC", value)))
    return collapse_whitespace(folded).casefold()
