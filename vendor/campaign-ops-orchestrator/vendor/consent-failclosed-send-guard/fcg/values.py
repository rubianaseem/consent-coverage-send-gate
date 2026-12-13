"""Fail-closed value registry for consent, suppression, bounce and subscription fields.

classify(field, raw) returns one of:
  block    the value is a listed opt-out / bounce / complaint / not-marketing value
  allow    the value is a listed benign value
  unknown  anything else, including values the registry lists as explicitly unknown ("null", "pending")
There is no fuzzy matching. The only transformation is formatting normalisation (key()): Unicode NFKC, trim,
casefold, '-' and '_' read as spaces, runs of spaces collapsed. A non-blank raw value whose key comes out empty
(for example "-") is unknown, never blank. Blank values follow the field's documented blank rule.
Consent is separate (consent()): only the canonical tokens in config/flag_values.json, no alias table.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMAIL_RE = re.compile(r"^[^@\s<>;,]+@[^@\s<>;,]+\.[a-z]{2,}$")


def load_registry(path=ROOT / "config" / "flag_values.json") -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def key(raw) -> str:
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw)).strip().casefold()
    s = re.sub(r"[-_]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def classify(field: str, raw, reg: dict) -> dict:
    t = reg["fields"][field]
    raw_s = "" if raw is None else str(raw)
    if not raw_s.strip():
        b = t["blank"]
        return {"state": b["state"], "key": "", "rule": "blank", "provenance": b["provenance"]}
    k = key(raw_s)
    if not k:
        return {"state": "unknown", "key": "", "rule": "punctuation_only", "provenance": "fail closed"}
    for state in ("block", "allow", "unknown"):
        if k in t[state]:
            return {"state": state, "key": k, "rule": "listed" if state != "unknown" else "listed_unknown",
                    "provenance": t[state][k]}
    return {"state": "unknown", "key": k, "rule": "unrecognised", "provenance": "fail closed"}


def consent(raw, lifecycle_stage: str, reg: dict) -> dict:
    """Returns state allow / hold with a code. Never 'block' (withdrawn consent is simply not sendable: hold)."""
    raw_s = "" if raw is None else str(raw)
    if not raw_s.strip():
        return {"state": "hold", "code": "CONSENT_MISSING", "key": ""}
    k = key(raw_s).replace(" ", "_")
    rule = reg["consent_canonical"].get(k) if k != "_note" else None
    if rule == "allow":
        return {"state": "allow", "code": "", "key": k}
    if rule == "allow_if_customer":
        ok = (lifecycle_stage or "").strip().lower() == "customer"
        return {"state": "allow" if ok else "hold", "code": "" if ok else "CONSENT_SOFT_OPT_IN_NOT_CUSTOMER", "key": k}
    if rule == "hold_for_review":
        return {"state": "hold", "code": "CONSENT_LEGITIMATE_INTEREST", "key": k}
    return {"state": "hold", "code": "CONSENT_UNRECOGNISED", "key": k}


def norm_address(raw) -> tuple[str, bool]:
    """Normalise an email address written in the ways exports write them. Returns (address, parsed_ok).
    Handles surrounding spaces, case, a mailto: prefix, 'Name <addr>' and <addr>, and trailing ; , . characters."""
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw)).strip()
    if not s:
        return "", True
    m = re.search(r"<([^<>]*)>", s)
    if m:
        s = m.group(1)
    s = s.strip().casefold()
    if s.startswith("mailto:"):
        s = s[7:]
    s = s.strip().rstrip(";,.").strip()
    return s, bool(EMAIL_RE.match(s))
