"""Row-level slice 2 checks, run on top of slice 1's validate_import() result.

Everything here can only ADD findings and flip a 'ready' row to 'held'. It never un-holds a row slice 1 held and never lowers a
tier. Checks: fail-closed picklist registry (with provenance), field-by-field blank semantics, PII in every free-text column
including obfuscated forms, and consent-type conflicts that slice 1's policy does not cover (hs_email_optout lifts).
"""
from __future__ import annotations

from collections import Counter

from ccp.mapping import prop_kind
from ccp.untrusted import screen
from ccp.util import sha256_bytes

from .dropped import dropped_findings
from .pii import is_obfuscated, pii_kinds
from .registry import blank_rule, norm_cell, resolve

SEV = {
    "REGISTRY_HOLD_UNRECOGNISED": "high", "REGISTRY_HOLD_INVALID_CHARS": "high", "REGISTRY_HOLD_AMBIGUOUS": "high",
    "REGISTRY_KEY_ACCEPTED": "info", "PII_OBFUSCATED": "high", "PII_IN_FREE_TEXT": "high",
    "CONSENT_OPTOUT_LIFT": "high", "CONSENT_CONFLICT_OPTOUT": "high",
    "BLANK_NO_CHANGE": "info", "BLANK_CONSENT_NEW_RECORD": "info",
    "DROPPED_CONSENT_COLUMN": "high", "DROPPED_CONSENT_HEADER": "medium", "DROPPED_COLUMN_FITS_PROPERTY": "medium",
    "DROPPED_BOOLEAN_COLUMN": "low", "HEADER_VOCAB_HELD": "medium",
}
RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "blocker": 4}
ENUM_CODES = {"UNKNOWN_PICKLIST_VALUE", "AMBIGUOUS_PICKLIST_VALUE"}


def fnd(code, row=None, prop=None, detail=""):
    return {"code": code, "severity": SEV[code], "row": row, "property": prop, "detail": detail}


def _shown(raw: str) -> str:
    t = (raw or "").strip()
    if screen(t) or any(ord(c) < 32 or 0x200b <= ord(c) <= 0x200f or ord(c) in (0xfeff, 0x2060) for c in t):
        return f"[hidden sha:{sha256_bytes(t.encode())[:8]}]"
    return t[:40]


def gate_rows(rows, decisions, snap, v, existing, policy2, registry, semantics) -> dict:
    """Mutates v['rows'] and returns {'findings', 'queue', 'stats'}."""
    active = [d for d in decisions if d["status"] == "mapped"]
    consent_props = set(policy2["consent_type_properties"])
    scan = set(policy2["free_text_scan_properties"])
    s1_codes: dict[tuple, set] = {}
    for f in v["findings"]:
        s1_codes.setdefault((f["row"], f["property"]), set()).add(f["code"])
    byrow = {r["row"]: r for r in v["rows"]}
    findings, queue, stats = [], {}, Counter()
    for n, row in enumerate(rows, 1):
        r = byrow[n]
        cur = existing.get(r["email"], {}) if r["email"] else {}
        new = []
        for d in active:
            prop, raw = d["target"], row[d["index"]]
            if prop_kind(snap, prop) == "enum":
                if not raw.strip():
                    if prop in consent_props:
                        rule = blank_rule(semantics, prop)
                        stats["blank_" + rule["action"]] += 1
                        if not cur:
                            new.append(fnd("BLANK_CONSENT_NEW_RECORD", n, prop, rule.get("new_record_meaning", "")))
                    continue
                res = resolve(snap, prop, raw, registry)
                if res["status"] == "ok":
                    if res["how"] == "registry":
                        stats["registry_key_" + res["source"].split(":")[0]] += 1
                    continue
                key = norm_cell(raw)
                hidden = _shown(raw).startswith("[hidden")
                qk = (prop, "[hidden]" if hidden else key)
                q = queue.setdefault(qk, {"property": prop, "key": "[hidden]" if hidden else key, "count": 0, "rows": [],
                                          "eligible": not hidden and prop not in registry["consent"],
                                          "note": "quarantined: instruction-like or invisible characters" if hidden else
                                          ("consent has no alias table" if prop in registry["consent"] else "")})
                q["count"] += 1
                q["rows"].append(n)
                if not (s1_codes.get((n, prop), set()) & ENUM_CODES):
                    code = {"invalid_chars": "REGISTRY_HOLD_INVALID_CHARS", "ambiguous": "REGISTRY_HOLD_AMBIGUOUS"}.get(res["status"], "REGISTRY_HOLD_UNRECOGNISED")
                    new.append(fnd(code, n, prop, f"'{_shown(raw)}' {res['how']}; held (fail closed)"))
                    stats["slice2_only_picklist_holds"] += 1
            if prop in scan and raw.strip():
                kinds = pii_kinds(raw)
                if kinds and "PII_IN_FREE_TEXT" not in s1_codes.get((n, prop), set()):
                    code = "PII_OBFUSCATED" if is_obfuscated(raw) else "PII_IN_FREE_TEXT"
                    new.append(fnd(code, n, prop, f"{', '.join(kinds)} in free text; value not shown"))
                    stats["slice2_only_pii"] += 1
        vals = r["values"]
        opt = policy2["optout_property"]
        if vals.get(opt) == "false" and (cur.get(opt) == "true" or cur.get("marketing_consent") == "withdrawn"):
            new.append(fnd("CONSENT_OPTOUT_LIFT", n, opt, "import would clear an existing opt-out or withdrawn consent; an import cannot lift an opt-out"))
        if vals.get("marketing_consent") == "granted" and cur.get(opt) == "true":
            new.append(fnd("CONSENT_CONFLICT_OPTOUT", n, "marketing_consent", "import sets consent granted while the record is opted out of all email"))
        if new:
            findings += new
            r["codes"] = sorted(set(r["codes"]) | {f["code"] for f in new if RANK[f["severity"]] >= 2})
            if any(RANK[f["severity"]] >= 2 for f in new) and r["status"] == "ready":
                r["status"] = "held"
                stats["rows_held_by_slice2_only"] += 1
    return {"findings": findings, "queue": queue, "stats": dict(stats)}


def dropped_as_findings(headers, columns, decisions, snap, registry, policy2) -> tuple[list[dict], list[dict]]:
    raw = dropped_findings(headers, columns, decisions, snap, registry, policy2)
    return [fnd(x["code"], None, x.get("property"), x["detail"]) for x in raw], raw


def vocab_held_findings(decisions) -> list[dict]:
    return [fnd("HEADER_VOCAB_HELD", None, d.get("target"), f"column '{d['header']}' held: {d['reason']}") for d in decisions
            if d["status"] == "held" and str(d.get("reason", "")).startswith(("VOCAB_VALUE_MISMATCH", "CONSENT_MAPPING_NEEDS_HEADER_EVIDENCE"))]
