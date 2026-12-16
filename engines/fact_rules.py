"""Precompiled lexical rules and exact normalization for LEDIS fact candidates."""

import re
from datetime import date
from decimal import Decimal

# Matching is line-local. Possessive repeats keep long digit runs and spaces linear.
_SPACE = r"[^\S\r\n]*+"
# Consume a punctuation-separated run once, even if grouping is invalid.
# Validate afterwards so a malformed prefix cannot expose an invented suffix.
_NUMBER = r"(?:(?:\d{1,3}(?:[ \u2009\u202f\u00a0]\d{3})++|\d++)(?:[.,]\d++)*+|\.\d++)"
_VALID_NUMBER = re.compile(
    r"(?:(?:\d{1,2}(?:,\d{2}(?=,))++,\d{3}|\d{1,3}(?:,\d{3})++|\d++)"
    r"(?:\.\d++)?|\.\d++)"
)
_CURRENCY = r"(?:INR|USD|EUR|GBP|Rs\.?|US\$|[₹$€£])"
_SCALE = r"(?:lakhs?|crores?|cr|thousands?|millions?|billions?|trillions?)"
_UNIT = (
    r"(?:percentage\s+points?|percent\s+points?|basis\s+points?|bps?|pp|"
    r"per\s*cent(?:age)?|[%％]|kWh|MWh|MW|kW|km|kg|tonnes?|"
    r"(?:(?:business|working|calendar)\s+)?(?:hours?|days?|weeks?|months?|years?|minutes?|seconds?))"
)
_DASH = r"[-‐‑‒–—−]"
_JOIN = rf"{_SPACE}(?:{_DASH}|to\b|through\b){_SPACE}"
_QUALIFIER = (
    r"(?:(?:(?:(?:must|shall|may|should|did|does|do|can)\s+)?not|cannot)"
    r"(?:\s+(?:be|to))?\s+"
    r"(?:exceed(?:ing|s)?|(?:greater|less|more|fewer)\s+than|over|under)|"
    r"at\s+(?:least|most)|(?:no\s+)?(?:more|less|fewer|greater)\s+than|up\s+to|"
    r"exceeds?|over|under|"
    r"approximately|approx\.?|about|around|nearly|within|before|after|"
    r"no\s+later\s+than|on\s+or\s+before|due(?:\s+by)?|deadline|"
    r"(?:minimum|maximum)(?:\s+of)?|from|(?P<between>between)|[<>]=?|[≤≥≈~])"
)
_MONTHS = ("january february march april may june july august september october "
           "november december").split()
_MONTH = "(?:" + "|".join(m + "|" + m[:3] for m in _MONTHS) + r"|sept)\.?"
_YEAR = r"(?:19|20|21)\d{2}"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = (
    rf"(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{4}}|"
    rf"\d{{1,2}}[-/]\d{{1,2}}[-/]\d{{2}}|"
    rf"{_DAY}[\s-]++{_MONTH},?[\s-]++\d{{4}}|{_MONTH}\s++{_DAY},?\s++\d{{4}})"
)
_FY = (rf"(?:FY|financial\s+year|fiscal\s+year){_SPACE}(?:{_YEAR}|\d{{2}})"
       rf"(?:{_SPACE}[-/–—‑]{_SPACE}(?:\d{{4}}|\d{{2}}))?")
_PERIOD = (rf"(?:Q[1-4]{_SPACE}(?:{_FY}|{_YEAR})|{_FY}|{_MONTH}\s++{_YEAR}|"
           rf"{_YEAR}[-/–]\d{{2}}(?![-/–]\d))")
_RANGE = rf"(?:{_JOIN}|(?(between)\s++and\s++|(?!)))"
PERIOD = re.compile(rf"(?:{_PERIOD}|{_YEAR})", re.I)
# Suppress a labelled identifier as one token, including its grouped components.
ID_LABEL = re.compile(
    r"(?:page|p\.|section|sec\.?|clause|phone|mobile|tel(?:ephone)?|fax|"
    r"account|a/c|acct|invoice|reference|ref|order|serial|employee|customer|"
    r"registration|policy|id|code|pin|zip|isbn|pan|gstin)"
    r"(?:\s+(?:no\.?|number|id|code))?", re.I
)
_PHONE = (
    r"(?:\+\d{1,3}[ -])?(?:\(\d{3}\)|\d{3})[ -]\d{3}[ -]\d{4}|"
    r"\+\d{1,3}[ -]?\d{5}[ -]?\d{5}"
)
_SKIP = (
    rf"(?:{ID_LABEL.pattern})\s*+[:#.-]?\s*+(?:{_PHONE}|"
    r"\d{4}(?:[ ]\d{4}){2,3}(?!\d|%)|"
    r"(?:[A-Z]{1,8}[-/])?\+?\d++(?:[./–-]\d++)*+(?:\s+of\s+\d++)?)|"
    rf"{_PHONE}|"
    rf"(?!(?:{_PERIOD}|{_CURRENCY}))[A-Z][A-Z0-9]*+[-_/]\d[\w/-]*|"
    rf"(?!{_DATE}\b)\d++(?:\.\d++){{2,}}"
)


def _amount(index: int) -> str:
    """Give endpoints separate capture groups to avoid re-parsing their text."""
    return (
        rf"(?P<sign{index}>[+−-]{_SPACE})?"
        rf"(?:(?P<currency{index}>{_CURRENCY}){_SPACE})?"
        rf"(?P<inner{index}>[+−-]{_SPACE})?"
        rf"(?P<number{index}>{_NUMBER})"
        rf"(?:{_SPACE}(?P<scale{index}>{_SCALE})\b)?"
        rf"(?:{_SPACE}(?P<unit{index}>{_UNIT}|{_CURRENCY}(?!{_SPACE}[+−-]?{_SPACE}\.?\d))(?!\w))?"
    )


TOKEN = re.compile(
    rf"(?<![\w.])(?<!\d,)(?:(?P<skip>{_SKIP})|"
    rf"(?:(?P<qualifier>{_QUALIFIER}|by(?=\s++(?:{_DATE}|{_PERIOD}|{_YEAR}\b))){_SPACE}:?{_SPACE})?"
    rf"(?:"
    rf"(?P<date>{_DATE})(?:{_RANGE}(?P<end_date>{_DATE}))?"
    rf"|(?P<period>{_PERIOD})"
    rf"|(?:(?P<outside>{_CURRENCY}){_SPACE}(?=\())?(?P<open>\({_SPACE})?{_amount(1)}"
    rf"(?:{_RANGE}{_amount(2)})?"
    rf"(?(open){_SPACE}\))"
    rf"))(?!\w|\.\d|,\d)"
    rf"(?:\s++(?P<suffix>or\s+(?:more|less|above|below|higher|lower))\b)?", re.I
)
DECLARATION = re.compile(
    rf"(?:(?P<currency>{_CURRENCY})(?:\s+in)?{_SPACE})?"
    rf"(?P<scale>{_SCALE})?(?:{_SPACE}(?P<unit>{_UNIT}))?", re.I
)
_CURRENCIES = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "$",
               "us$": "USD", "usd": "USD", "eur": "EUR", "€": "EUR", "gbp": "GBP", "£": "GBP"}
_POWERS = {"thousand": 3, "lakh": 5, "million": 6, "crore": 7, "cr": 7, "billion": 9, "trillion": 12}
_ACCOUNTING = re.compile(r"\s*(?:(?:loss|profit|balance|revenue|expenses?|income)\s*[:=]\s*)?", re.I)
_UNITS = {"%": "%", "％": "%", "percent": "%", "percentage": "%", "per cent": "%",
          "basis point": "bps", "basis points": "bps", "bp": "bps", "bps": "bps", "pp": "pp",
          "percentage point": "pp", "percentage points": "pp", "percent points": "pp",
          "percent point": "pp", "kg": "kg", "km": "km", "kw": "kW",
          "kwh": "kWh", "tonne": "tonnes", "tonnes": "tonnes"}
_DATE_PARTS = re.compile(r"[A-Za-z]+|\d++")
_SEPARATORS = re.compile(r"[\s,]")


def _date_value(raw: str) -> str | None:
    parts = [x for x in _DATE_PARTS.findall(raw) if x.lower() not in ("st", "nd", "rd", "th")]
    first, second, last = parts
    if first.isalpha() or second.isalpha():
        month, day = (first, second) if first.isalpha() else (second, first)
        month = next(i for i, m in enumerate(_MONTHS, 1) if m.startswith(month.lower()[:3]))
        year = last
    elif len(first) == 4:
        year, month, day = parts
    elif len(last) != 4:
        return None  # No century expansion.
    elif int(first) > 12:
        day, month, year = parts
    elif int(second) > 12:
        month, day, year = parts
    else:
        return None  # Both day/month orders are possible.
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def _decimal(raw: str, scale: str | None, negative: bool) -> str:
    """Shift the base-ten exponent without rounding to the decimal context precision."""
    value = Decimal(_SEPARATORS.sub("", raw))
    _, digits, exponent = value.as_tuple()
    shift = _POWERS[scale.lower().rstrip("s")] if scale else 0
    return format(Decimal((int(negative), digits, exponent + shift)), "f")


def _unit(raw: str | None) -> str | None:
    if not raw:
        return None
    if raw.lower() in ("mw", "mwh"):
        return raw
    key = " ".join(raw.lower().split())
    return _CURRENCIES.get(key, _UNITS.get(key, key))


def normalize(match: re.Match, declaration: re.Match | None = None) -> tuple[str | None, str | None]:
    """Return a text value and unit. Keep ambiguous values raw-only."""
    if match["date"]:
        start = _date_value(match["date"])
        if match["end_date"]:
            end = _date_value(match["end_date"])
            return (f"{start}..{end}" if start and end else None), "date"
        return start, "date"
    if match["period"]:
        return match["period"], "period"

    default = declaration.groupdict() if declaration else {}
    units = [_unit(match[f"currency{i}"] or match[f"unit{i}"]) for i in (1, 2)]
    if all(units) and units[0] != units[1]:
        return None, None
    declared = _unit(default.get("currency") or default.get("unit"))
    unit = _unit(match["outside"]) or units[0] or units[1] or declared
    if match["open"]:
        # Prose parentheses often introduce an explanation rather than a loss.
        if (unit not in _CURRENCIES.values()
                or not _ACCOUNTING.fullmatch(match.string, 0, match.start())
                or match.string[match.end():].strip(" \t.;")):
            return None, unit
    values = []
    for i in (1, 2):
        if not match[f"number{i}"]:
            break
        raw = match[f"number{i}"]
        if ("," in raw and any(ch.isspace() for ch in raw)) or not _VALID_NUMBER.fullmatch("".join(raw.split())):
            return None, unit
        if match[f"sign{i}"] and match[f"inner{i}"]:
            return None, unit
        scale = match[f"scale{i}"]
        # In "10 to 12 million" the trailing scale applies to both short
        # endpoints. Repeated currencies or grouped figures stand on their own.
        short = len(raw.partition(".")[0]) <= 3 and "," not in raw and not any(ch.isspace() for ch in raw)
        if (i == 1 and short and not scale and match["scale2"]
                and not match["currency2"] and not match["unit1"]):
            scale = match["scale2"]
        if i == 2 and short and not scale and match["scale1"] and not units[1]:
            return None, unit
        if not scale and (unit == declared or not unit):
            scale = default.get("scale")
        sign = match[f"sign{i}"] or match[f"inner{i}"] or ""
        if match["open"] and sign.startswith("+"):
            return None, unit
        negative = bool(match["open"]) or sign.startswith(("-", "−"))
        values.append(_decimal(raw, scale, negative))
    if (not unit and not declaration and not match["scale1"]
            and all(PERIOD.fullmatch(x) for x in values)):
        unit = "year"
    return "..".join(values), unit
