"""Deterministic import validators. Every check here holds data rather than guessing.

A row with any finding of severity medium or above is HELD for review as a whole; the rest of the file can go.
Columns that are held (swapped, type mismatch, duplicate target, model-proposed) are excluded from the apply set.
"""
from __future__ import annotations

from . import picklist
from .mapping import prop_kind
from .schema import Snapshot
from .untrusted import screen
from .values import fix_mojibake, has_mojibake, is_email, parse_date, parse_number, phone_ok, pii_in_text, redact

SEVERITY = {
    "EMPTY_FILE": "blocker", "NO_IDENTIFIER": "blocker",
    "INJECTION_TEXT": "high", "UNKNOWN_PICKLIST_VALUE": "high", "AMBIGUOUS_PICKLIST_VALUE": "high",
    "LIFECYCLE_REGRESSION": "high", "CONSENT_UPGRADE": "high", "CONSENT_NO_SOURCE": "high",
    "PII_IN_FREE_TEXT": "high", "SWAPPED_COLUMNS": "high", "TYPE_MISMATCH": "high", "MISSING_REQUIRED": "high",
    "INVALID_EMAIL": "medium", "DUPLICATE_ROW": "medium", "ENCODING_MOJIBAKE": "medium", "ENCODING_NOT_UTF8": "medium",
    "INVALID_NUMBER": "medium", "INVALID_DATE": "medium", "INVALID_PHONE": "medium", "PROTECTED_OVERWRITE": "medium",
    "DUPLICATE_TARGET": "medium", "MODEL_MAPPING_NEEDS_REVIEW": "medium", "LIFECYCLE_OTHER": "medium",
    "HEADER_QUARANTINED": "high",
    "UNMAPPED_COLUMN": "low", "DOWNSTREAM_IMPACT": "low",
    "BOM_STRIPPED": "info", "WHITESPACE_TRIMMED": "info", "DATE_NORMALISED": "info", "ALIAS_RESOLVED": "info",
}
RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "blocker": 4}


def finding(code: str, row=None, prop=None, detail: str = "") -> dict:
    return {"code": code, "severity": SEVERITY[code], "row": row, "property": prop, "detail": detail}


def _column_findings(decisions: list[dict]) -> list[dict]:
    out = []
    for d in decisions:
        r = d.get("reason", "")
        if d["status"] == "unmapped":
            out.append(finding("UNMAPPED_COLUMN", None, None, f"column '{d['header']}' not imported ({r or 'no match'})"))
        elif d["status"] == "held":
            code = r.split(" ")[0].rstrip(":") if r else "TYPE_MISMATCH"
            if code == "INJECTION_TEXT":
                code = "HEADER_QUARANTINED"
            if code not in SEVERITY:
                code = "TYPE_MISMATCH"
            label = "[quarantined header]" if code == "HEADER_QUARANTINED" else d["header"]
            out.append(finding(code, None, d.get("target"), f"column '{label}' held: {r}"))
    return out


def validate_import(headers, rows, decisions, snapshot: Snapshot, existing: dict, policy: dict, aliases: dict,
                    file_findings=()) -> dict:
    findings = [finding(c) if c in SEVERITY else finding("ENCODING_NOT_UTF8") for c in file_findings]
    if not rows:
        findings.append(finding("EMPTY_FILE", detail="no data rows"))
        return {"findings": findings, "rows": [], "columns_dropped": []}
    findings += _column_findings(decisions)
    active = [d for d in decisions if d["status"] == "mapped"]
    ident = policy["identifier_property"]
    if not any(d["target"] == ident for d in active):
        findings.append(finding("NO_IDENTIFIER", detail=f"no usable '{ident}' column; nothing can be matched safely"))
    order = snapshot.lifecycle_order
    lc, cp, cs = policy["lifecycle_property"], policy["consent_property"], policy["consent_source_property"]
    seen, trimmed, results = {}, 0, []
    for n, row in enumerate(rows, start=1):
        rf, vals = [], {}
        for c in row:
            if screen(c):
                rf.append(finding("INJECTION_TEXT", n, None, "instruction-like text quarantined; not shown"))
                break
        for d in active:
            prop, raw = d["target"], row[d["index"]]
            v = raw.strip()
            if v != raw:
                trimmed += 1
            if not v:
                continue
            if has_mojibake(v):
                fx = fix_mojibake(v)
                rf.append(finding("ENCODING_MOJIBAKE", n, prop, f"garbled characters; suggested fix '{fx}'" if fx else "garbled characters"))
                continue
            kind = prop_kind(snapshot, prop)
            if kind == "email":
                if not is_email(v):
                    rf.append(finding("INVALID_EMAIL", n, prop, "not a valid email address"))
                    continue
                v = v.lower()
            elif kind == "enum":
                st, val, how = picklist.resolve(snapshot, prop, v, aliases)
                if st == "unknown":
                    rf.append(finding("UNKNOWN_PICKLIST_VALUE", n, prop, f"'{v}' is {how}; held (fail closed)"))
                    continue
                if st == "ambiguous":
                    rf.append(finding("AMBIGUOUS_PICKLIST_VALUE", n, prop, f"'{v}': {how}"))
                    continue
                if how == "approved_alias":
                    rf.append(finding("ALIAS_RESOLVED", n, prop, f"'{v}' -> {val}"))
                v = val
            elif kind == "number":
                ok, num, how = parse_number(v)
                if not ok:
                    rf.append(finding("INVALID_NUMBER", n, prop, f"'{v}': {how}"))
                    continue
                v = str(int(num)) if num is not None and float(num).is_integer() else str(num)
            elif kind == "date":
                ok, iso_d, how = parse_date(v)
                if not ok:
                    rf.append(finding("INVALID_DATE", n, prop, f"'{v}': {how}"))
                    continue
                if how != "iso":
                    rf.append(finding("DATE_NORMALISED", n, prop, f"'{v}' -> {iso_d}"))
                v = iso_d
            elif kind == "phone":
                if not phone_ok(v):
                    rf.append(finding("INVALID_PHONE", n, prop, "not a phone number"))
                    continue
            if prop in policy["pii_scan_properties"]:
                kinds = pii_in_text(v)
                if kinds:
                    rf.append(finding("PII_IN_FREE_TEXT", n, prop, f"{', '.join(kinds)} in free text; redacted: '{redact(v)[:80]}'"))
                    continue
            vals[prop] = v
        email = vals.get(ident, "")
        if not email and not any(f["code"] in ("INVALID_EMAIL", "ENCODING_MOJIBAKE") and f["property"] == ident for f in rf):
            rf.append(finding("MISSING_REQUIRED", n, ident, "no email; row cannot be matched or created"))
        cur = existing.get(email, {}) if email else {}
        if email:
            if email in seen:
                rf.append(finding("DUPLICATE_ROW", n, ident, f"same email as row {seen[email]}"))
            else:
                seen[email] = n
        if lc in vals and cur.get(lc):
            new, old = vals[lc], cur[lc]
            if new == "other" and old != "other":
                rf.append(finding("LIFECYCLE_OTHER", n, lc, f"{old} -> other"))
            elif new in order and old in order and order.index(new) < order.index(old):
                rf.append(finding("LIFECYCLE_REGRESSION", n, lc, f"{old} -> {new} moves backwards"))
        if vals.get(cp) == "granted":
            if cur.get(cp) in policy["consent_downgrade_only"]:
                rf.append(finding("CONSENT_UPGRADE", n, cp, f"{cur.get(cp)} -> granted by import"))
            elif not (vals.get(cs) or cur.get(cs)):
                rf.append(finding("CONSENT_NO_SOURCE", n, cp, "granted with no consent source"))
        for prop in policy["protected_properties"]:
            if prop in vals and cur.get(prop) and vals[prop] != cur[prop]:
                rf.append(finding("PROTECTED_OVERWRITE", n, prop, f"would overwrite {cur[prop]} with {vals[prop]}"))
        held = any(RANK[f["severity"]] >= RANK["medium"] for f in rf)
        findings += rf
        results.append({"row": n, "email": email, "status": "held" if held else "ready", "exists": bool(cur),
                        "values": vals, "codes": sorted({f["code"] for f in rf})})
    if trimmed:
        findings.append(finding("WHITESPACE_TRIMMED", detail=f"{trimmed} cells trimmed"))
    dropped = [d["header"] if d.get("reason", "").split(" ")[0] != "INJECTION_TEXT" else "[quarantined header]"
               for d in decisions if d["status"] != "mapped"]
    return {"findings": findings, "rows": results, "columns_dropped": dropped}
