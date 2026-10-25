"""Deterministic value normalization. Every function either returns a value or raises
:class:`NormalizationError` with a stable code - nothing is guessed or silently rounded."""

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Final

from procurement.core.text import ascii_digits, collapse_whitespace, fold_persian_letters


class NormalizationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class DecimalLocale(StrEnum):
    AUTO = "auto"  # infer when unambiguous, otherwise reject
    US = "us"  # 1,234.56
    EU = "eu"  # 1.234,56


class DateOrder(StrEnum):
    DMY = "dmy"
    MDY = "mdy"


ISO_4217: Final = frozenset(
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN "
    "BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD "
    "FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY "
    "KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP "
    "MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR "
    "RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT "
    "TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW "
    "ZWL ".split()
)
# "IRT" is not ISO 4217. It is accepted only as an explicit label for the TOMAN denomination of
# IRR (1 Toman = 10 Rial) and only where the caller opts in (allow_toman=True); callers convert
# the amount to IRR immediately, so "IRT" is never a persisted currency.
TOMAN_LABEL: Final = "IRT"
TOMAN_TO_RIAL: Final = Decimal(10)
# word -> label. None = the word names several currencies (rial/riyal: IRR, OMR, QAR, YER, SAR...).
_CURRENCY_WORDS: Final[dict[str, str | None]] = {
    "ریال": "IRR",  # Persian script: unambiguously the Iranian rial
    "rial": None,
    "rials": None,
    "riyal": None,
    "riyals": None,
    "تومان": TOMAN_LABEL,
    "toman": TOMAN_LABEL,
    "tomans": TOMAN_LABEL,
    "irt": TOMAN_LABEL,
}
_WORD_ALTERNATION = "|".join(sorted(_CURRENCY_WORDS, key=len, reverse=True))
_TRAILING_WORD = re.compile(rf"^(?P<num>.*?)\s*(?P<word>{_WORD_ALTERNATION})$", re.IGNORECASE)
_LEADING_WORD = re.compile(rf"^(?P<word>{_WORD_ALTERNATION})\s*(?P<num>.*)$", re.IGNORECASE)
_UNAMBIGUOUS_SYMBOLS: Final = {"€": "EUR", "£": "GBP"}
_AMBIGUOUS_SYMBOLS: Final = ("$", "¥", "kr", "₹", "₩")  # shared by several currencies

# Only equivalences confirmed so far. Anything else is kept as written (cleaned), never guessed.
# Extend without code changes via a JSON file {"alias": "CANONICAL"} (see load_unit_aliases).
DEFAULT_UNIT_ALIASES: Final = {
    "pc": "PCS",
    "pcs": "PCS",
    "piece": "PCS",
    "pieces": "PCS",
    "kg": "KG",
    "kgs": "KG",
    "kilogram": "KG",
    "kilograms": "KG",
}

QUANTITY_MAX_PLACES: Final = 6
PRICE_MAX_PLACES: Final = 4
MAX_INTEGER_DIGITS: Final = 12

_SPACES = re.compile(r"[\s\u00a0\u202f\u2009']")
_PLAIN_NUMBER = re.compile(r"^[0-9.,]+$")
_TRAILING_CODE = re.compile(r"^(?P<num>.*?)\s*(?P<code>[A-Za-z]{3})$")
_LEADING_CODE = re.compile(r"^(?P<code>[A-Za-z]{3})\s*(?P<num>.*)$")
_DMY_MDY = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_SLASH = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


def _check_grouped(integer_part: str, sep: str) -> None:
    pattern = re.compile(r"^\d{1,3}(?:" + re.escape(sep) + r"\d{3})+$")
    if not pattern.match(integer_part):
        raise NormalizationError("INVALID_DECIMAL", "misplaced thousands separator")


def parse_decimal(raw: str, *, locale: DecimalLocale = DecimalLocale.AUTO) -> Decimal:
    """Parse a plain numeric string (optional sign or accounting parentheses)."""
    text = _SPACES.sub("", ascii_digits(raw))
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    if text and text[0] in "+-":
        negative = negative or text[0] == "-"
        text = text[1:]
    if not text or not _PLAIN_NUMBER.match(text) or text in {".", ","}:
        raise NormalizationError("INVALID_DECIMAL", "not a decimal number")

    dec_sep: str | None
    thousands: str | None
    has_dot, has_comma = "." in text, "," in text
    if has_dot and has_comma:
        dec_sep = "." if text.rfind(".") > text.rfind(",") else ","
        thousands = "," if dec_sep == "." else "."
    elif has_dot or has_comma:
        sep = "." if has_dot else ","
        if text.count(sep) > 1:
            dec_sep, thousands = None, sep  # repeated separator can only be grouping
        elif locale is DecimalLocale.US:
            dec_sep, thousands = (".", ",") if sep == "." else (None, ",")
        elif locale is DecimalLocale.EU:
            dec_sep, thousands = (",", ".") if sep == "," else (None, ".")
        else:
            before, after = text.split(sep)
            if len(after) == 3 and 1 <= len(before) <= 3 and before != "0":
                raise NormalizationError(
                    "AMBIGUOUS_DECIMAL",
                    f"'{text}' could be a thousands-grouped integer or a decimal; "
                    "set an explicit decimal locale",
                )
            dec_sep, thousands = sep, None
    else:
        dec_sep = thousands = None

    integer_part, _, fraction = text.partition(dec_sep) if dec_sep else (text, "", "")
    if thousands and thousands in integer_part:
        _check_grouped(integer_part, thousands)
        integer_part = integer_part.replace(thousands, "")
    if not integer_part and not fraction:
        raise NormalizationError("INVALID_DECIMAL", "not a decimal number")
    try:
        value = Decimal(f"{integer_part or '0'}.{fraction}" if fraction else integer_part)
    except InvalidOperation as exc:
        raise NormalizationError("INVALID_DECIMAL", "not a decimal number") from exc
    return -value if negative else value


def _check_bounds(value: Decimal, max_places: int) -> None:
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    if -exponent > max_places:
        raise NormalizationError(
            "PRECISION_EXCEEDED", f"more than {max_places} decimal places; refusing to round"
        )
    if len(value.as_tuple().digits) + min(exponent, 0) > MAX_INTEGER_DIGITS:
        raise NormalizationError("VALUE_OUT_OF_RANGE", "number has too many integer digits")


def parse_quantity(raw: str, *, locale: DecimalLocale = DecimalLocale.AUTO) -> Decimal:
    value = parse_decimal(raw, locale=locale)
    if value <= 0:
        raise NormalizationError("NON_POSITIVE_QUANTITY", "quantity must be greater than zero")
    _check_bounds(value, QUANTITY_MAX_PLACES)
    return value


def _word_label(word: str, *, allow_toman: bool) -> str:
    label = _CURRENCY_WORDS[word.casefold()]
    if label is None:
        raise NormalizationError(
            "AMBIGUOUS_CURRENCY",
            f"'{word}' names several currencies (IRR, OMR, QAR, YER, ...); use the ISO code",
        )
    if label == TOMAN_LABEL and not allow_toman:
        raise NormalizationError(
            "UNSUPPORTED_DENOMINATION", "Toman amounts are not supported in this context"
        )
    return label


def parse_currency(raw: str, *, allow_toman: bool = False) -> str:
    """ISO 4217 code, or - only with ``allow_toman`` - the label ``IRT`` (Toman denomination)."""
    text = fold_persian_letters(raw).strip()
    if text in _UNAMBIGUOUS_SYMBOLS:
        return _UNAMBIGUOUS_SYMBOLS[text]
    if text.casefold() in _CURRENCY_WORDS:
        return _word_label(text, allow_toman=allow_toman)
    if text in _AMBIGUOUS_SYMBOLS:
        raise NormalizationError(
            "AMBIGUOUS_CURRENCY", f"symbol '{text}' is shared by several currencies; use ISO code"
        )
    code = text.upper()
    if code == TOMAN_LABEL:
        return _word_label(code.lower(), allow_toman=allow_toman)
    if code not in ISO_4217:
        raise NormalizationError("INVALID_CURRENCY", "not a recognised ISO 4217 currency code")
    return code


def parse_price(
    raw: str, *, locale: DecimalLocale = DecimalLocale.AUTO, allow_toman: bool = False
) -> tuple[Decimal, str | None]:
    """Parse a price, returning (amount, currency embedded in the text, if any)."""
    text = fold_persian_letters(raw).strip()
    currency: str | None = None
    word_match = _TRAILING_WORD.match(text) or _LEADING_WORD.match(text)
    if word_match and word_match.group("num").strip():
        currency = _word_label(word_match.group("word"), allow_toman=allow_toman)
        text = word_match.group("num")
    for symbol, code in _UNAMBIGUOUS_SYMBOLS.items():
        if currency is None and symbol in text:
            currency, text = code, text.replace(symbol, "")
            break
    if currency is None:
        for symbol in _AMBIGUOUS_SYMBOLS:
            if symbol in text:
                raise NormalizationError(
                    "AMBIGUOUS_CURRENCY",
                    f"symbol '{symbol}' is shared by several currencies; use ISO code",
                )
        match = _LEADING_CODE.match(text) or _TRAILING_CODE.match(text)
        if match and match.group("num").strip() and not match.group("num").strip().isalpha():
            currency = parse_currency(match.group("code"), allow_toman=allow_toman)
            text = match.group("num")
    amount = parse_decimal(text.strip(), locale=locale)
    if amount < 0:
        raise NormalizationError("NEGATIVE_AMOUNT", "price must not be negative")
    _check_bounds(amount, PRICE_MAX_PLACES)
    return amount, currency


MIN_GREGORIAN_YEAR: Final = 1900  # below this a 4-digit year is most likely a Jalali (Persian) date


def parse_date(raw: str, *, cell_type: str | None = None, order: DateOrder | None = None) -> date:
    text = ascii_digits(raw).strip()
    if (match := re.match(r"^(\d{4})[/.-]\d{1,2}[/.-]\d{1,2}$", text)) and int(
        match.group(1)
    ) < MIN_GREGORIAN_YEAR:
        raise NormalizationError(
            "UNSUPPORTED_CALENDAR",
            "year looks like a Jalali (Persian) date; Jalali dates are not converted - "
            "supply a Gregorian date",
        )
    if cell_type == "datetime":  # native spreadsheet date: unambiguous ISO text from the parser
        try:
            return datetime.fromisoformat(text).date()
        except ValueError as exc:
            raise NormalizationError("INVALID_DATE", "unreadable spreadsheet date") from exc
    try:
        if match := _ISO_DATE.match(text) or _ISO_SLASH.match(text):
            year, month, day = (int(g) for g in match.groups())
            return date(year, month, day)
        if match := _DMY_MDY.match(text):
            first, second, year = (int(g) for g in match.groups())
            if order is DateOrder.DMY:
                return date(year, second, first)
            if order is DateOrder.MDY:
                return date(year, first, second)
            if first == second:
                return date(year, first, second)
            if first > 12:  # only DMY is possible
                return date(year, second, first)
            if second > 12:  # only MDY is possible
                return date(year, first, second)
            raise NormalizationError(
                "AMBIGUOUS_DATE", f"'{text}' is valid as both day-first and month-first"
            )
    except NormalizationError:
        raise
    except ValueError as exc:
        raise NormalizationError("INVALID_DATE", "not a real calendar date") from exc
    raise NormalizationError("INVALID_DATE", "unrecognised date format")


def parse_line_number(raw: str) -> int:
    text = raw.strip()
    if not re.fullmatch(r"\d{1,6}(?:\.0+)?", text):
        raise NormalizationError("INVALID_LINE_NUMBER", "line number must be a positive integer")
    value = int(text.split(".")[0])
    if value < 1:
        raise NormalizationError("INVALID_LINE_NUMBER", "line number must be a positive integer")
    return value


def load_unit_aliases(path: Path | None = None) -> dict[str, str]:
    """Defaults plus an optional operator-supplied JSON mapping of alias -> canonical code."""
    aliases = dict(DEFAULT_UNIT_ALIASES)
    if path is not None:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in loaded.items()
        ):
            raise ValueError("unit alias file must be a JSON object of string -> string")
        aliases.update({k.casefold().strip(): v.strip().upper() for k, v in loaded.items()})
    return aliases


def normalize_unit(raw: str, aliases: Mapping[str, str] | None = None) -> str:
    """Known aliases map to a canonical code; unknown units are kept (cleaned), never guessed.
    The original text always remains available in the record's raw fields."""
    cleaned = collapse_whitespace(raw)
    table = DEFAULT_UNIT_ALIASES if aliases is None else aliases
    return table.get(cleaned.casefold().rstrip("."), cleaned)
