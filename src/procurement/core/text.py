import re
import unicodedata

_WS = re.compile(r"\s+")


def collapse_whitespace(value: str) -> str:
    return _WS.sub(" ", value).strip()


def normalize_name(value: str) -> str:
    """Deterministic comparison key for organization/supplier names (NFKC, casefold, single spaces).

    This is an *exact-match* key only. It is never used to merge records automatically.
    """
    return collapse_whitespace(unicodedata.normalize("NFKC", value)).casefold()
