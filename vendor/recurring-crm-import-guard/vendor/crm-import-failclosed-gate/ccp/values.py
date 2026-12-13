"""Deterministic value parsers and detectors (types, encoding, PII). No guessing: ambiguous input is held."""
from __future__ import annotations

import re
from datetime import date

EMAIL_RX = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_IN_TEXT = re.compile(r"(?<![\w])(\+?\d[\d\s().-]{8,}\d)(?![\w])")
NI_NUMBER = re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b", re.I)
DOB_RX = re.compile(r"\b(dob|date of birth|born on)\b", re.I)
CARD_RX = re.compile(r"\b(?:\d[ -]?){13,19}\b")
MOJIBAKE_RX = re.compile(r"(Ã[\x80-\xBF¡-ÿ])|(â€)|(Â[ -¿])|\ufffd")


def is_email(v: str) -> bool:
    return bool(EMAIL_RX.match((v or "").strip()))


def has_mojibake(v: str) -> bool:
    return bool(MOJIBAKE_RX.search(v or ""))


def fix_mojibake(v: str) -> str | None:
    """Best-effort repair suggestion for UTF-8 read as cp1252. Returned to the reviewer, never auto-applied."""
    try:
        fixed = v.encode("cp1252").decode("utf-8")
        return fixed if fixed != v else None
    except (UnicodeEncodeError, UnicodeDecodeError):
        return None


def parse_number(v: str) -> tuple[bool, float | None, str]:
    s = (v or "").strip()
    if not s:
        return True, None, "blank"
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return True, float(s), "plain"
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):
        return True, float(s.replace(",", "")), "thousands_separator"
    return False, None, "not a plain number (currency symbols, ranges, k/m suffixes and decimal commas are held)"


def parse_date(v: str) -> tuple[bool, str | None, str]:
    s = (v or "").strip()
    if not s:
        return True, None, "blank"
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    try:
        if m:
            return True, date(int(m[1]), int(m[2]), int(m[3])).isoformat(), "iso"
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if m:
            a, b, y = int(m[1]), int(m[2]), int(m[3])
            if a > 12 and b <= 12:
                return True, date(y, b, a).isoformat(), "dd/mm/yyyy (unambiguous)"
            if b > 12 and a <= 12:
                return True, date(y, a, b).isoformat(), "mm/dd/yyyy (unambiguous)"
            if a == b:
                return True, date(y, a, b).isoformat(), "day equals month"
            return False, None, "ambiguous day/month order"
    except ValueError:
        return False, None, "not a real calendar date"
    return False, None, "unrecognised date format (use YYYY-MM-DD)"


def phone_ok(v: str) -> bool:
    digits = re.sub(r"\D", "", v or "")
    return 7 <= len(digits) <= 15 and not re.search(r"[A-Za-z]", (v or "").replace("ext", ""))


def _luhn(num: str) -> bool:
    d = [int(c) for c in num][::-1]
    total = sum(d[0::2]) + sum(sum(divmod(2 * x, 10)) for x in d[1::2])
    return total % 10 == 0


def pii_in_text(v: str) -> list[str]:
    """Kinds of personal data found in free text. Notes should not carry contact details or identifiers."""
    s = v or ""
    kinds = []
    if EMAIL_IN_TEXT.search(s):
        kinds.append("email")
    if PHONE_IN_TEXT.search(s):
        kinds.append("phone")
    if NI_NUMBER.search(s):
        kinds.append("national_insurance")
    if DOB_RX.search(s):
        kinds.append("date_of_birth")
    for m in CARD_RX.finditer(s):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            kinds.append("card_number")
            break
    return kinds


def redact(v: str) -> str:
    s = EMAIL_IN_TEXT.sub("[email]", v or "")
    s = NI_NUMBER.sub("[ni-number]", s)
    s = CARD_RX.sub(lambda m: "[number]" if len(re.sub(r"\D", "", m.group())) >= 13 else m.group(), s)
    s = PHONE_IN_TEXT.sub("[phone]", s)
    return s


def kind_fit(kind: str, values: list[str]) -> float:
    """Share of non-blank values that look like the given kind. Used to catch swapped or mislabeled columns."""
    vals = [v.strip() for v in values if v and v.strip()]
    if not vals:
        return 1.0
    if kind == "email":
        ok = sum(is_email(v) for v in vals)
    elif kind == "number":
        ok = sum(parse_number(v)[0] or bool(re.search(r"\d", v)) for v in vals)
    elif kind == "date":
        ok = sum(bool(re.search(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}", v)) for v in vals)
    elif kind == "phone":
        ok = sum(len(re.sub(r"\D", "", v)) >= 7 for v in vals)
    elif kind == "text":
        ok = sum(not is_email(v) and not re.fullmatch(r"[\d\s,.\-/+()]+", v) for v in vals)
    else:
        return 1.0
    return ok / len(vals)
