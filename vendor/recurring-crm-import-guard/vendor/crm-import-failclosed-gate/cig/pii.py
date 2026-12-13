"""PII in free text, including obfuscated forms. Slice 1 (ccp/values.py) catches plain emails, phone numbers, NI numbers, card
numbers and date-of-birth markers in the notes column. This adds: de-obfuscation of 'name [at] host [dot] com', '(at)', '{at}',
'name at host dot com'; full-width and zero-width characters (NFKC and invisible-character stripping); spelled-out digit runs;
and scanning every free-text property, not only notes. Detection is deliberately conservative about benign phrases: the bare
'at ... dot' form needs both words in an address-shaped sequence.
"""
from __future__ import annotations

import re
import unicodedata

from ccp.values import pii_in_text

INVIS = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
BR_AT = re.compile(r"\s*[\[\(\{<]\s*at\s*[\]\)\}>]\s*", re.I)
BR_DOT = re.compile(r"\s*[\[\(\{<]\s*dot\s*[\]\)\}>]\s*", re.I)
BARE = re.compile(r"(\b[\w.+-]+)\s+at\s+([\w-]+(?:\s+dot\s+[\w-]+)+)\b", re.I)
WORD_DIGITS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
               "seven": "7", "eight": "8", "nine": "9"}
MULT = {"double": 2, "triple": 3}


def deobfuscate(text: str) -> str:
    t = unicodedata.normalize("NFKC", INVIS.sub("", text or ""))
    t = BR_AT.sub("@", t)
    t = BR_DOT.sub(".", t)
    t = BARE.sub(lambda m: m.group(1) + "@" + re.sub(r"\s+dot\s+", ".", m.group(2), flags=re.I), t)
    return t


def spelled_digit_run(text: str, min_digits: int = 9) -> bool:
    toks = re.findall(r"[a-z]+", unicodedata.normalize("NFKC", text or "").lower())
    run, mult = 0, 1
    for tok in toks:
        if tok in MULT:
            mult = MULT[tok]
            continue
        if tok in WORD_DIGITS:
            run += mult
            mult = 1
            if run >= min_digits:
                return True
        else:
            run, mult = 0, 1
    return False


def pii_kinds(text: str) -> list[str]:
    """Kinds of personal data in free text, after de-obfuscation. Superset of ccp.values.pii_in_text."""
    kinds = list(pii_in_text(text))
    for k in pii_in_text(deobfuscate(text)):
        if k not in kinds:
            kinds.append(k)
    if "phone" not in kinds and spelled_digit_run(text):
        kinds.append("phone")
    return kinds


def is_obfuscated(text: str) -> bool:
    """True when slice 1's plain scan would miss it but this scan finds it."""
    return bool(pii_kinds(text)) and not pii_in_text(text)
