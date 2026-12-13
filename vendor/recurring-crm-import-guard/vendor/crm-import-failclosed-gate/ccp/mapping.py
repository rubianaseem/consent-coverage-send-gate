"""Header-to-property mapping with confidence, plus the difflib baseline it is measured against.

Deterministic steps, in order (first hit wins):
  1. exact match on internal name or label (0.99)
  2. curated synonym from config/header_synonyms.json (0.95)
  3. longest curated synonym contained in the header, if unique (0.80)
  4. value evidence for unresolved headers: a column whose values resolve to exactly one free picklist,
     or are emails/dates for a free email/date property (0.80)
  5. optional model proposal for what is still unresolved (capped at 0.80 and always HELD for review)
Then content checks: a column whose values do not fit its target type is held; two columns whose values fit
each other's targets are flagged as swapped and held with the swap proposed. Two columns on one target: the
lower-confidence one is held. Below policy mapping_min_confidence nothing is mapped.
"""
from __future__ import annotations

import difflib
import json

from . import picklist
from .schema import Snapshot
from .untrusted import screen
from .util import norm_key
from .values import fix_mojibake, has_mojibake, is_email, kind_fit

SUBSTRING_STOP = {"title", "stage", "status", "source", "first", "last", "account", "role", "mail", "note",
                  "notes", "interest", "channel", "region", "consent"}


def prop_kind(snapshot: Snapshot, prop: str) -> str:
    p = snapshot.props[prop]
    if prop == "email":
        return "email"
    if p["type"] == "enumeration":
        return "enum"
    if p["type"] == "number":
        return "number"
    if p["type"] == "date":
        return "date"
    if p.get("field_type") == "phonenumber":
        return "phone"
    return "text"


def fit(snapshot: Snapshot, prop: str, values: list[str], aliases: dict) -> float:
    kind = prop_kind(snapshot, prop)
    if kind != "enum":
        return kind_fit(kind, values)
    vals = [v for v in values if v and v.strip()]
    if not vals:
        return 1.0
    return sum(picklist.resolve(snapshot, prop, v, aliases)[0] == "ok" for v in vals) / len(vals)


def _clean_header(h: str) -> str:
    if has_mojibake(h):
        return fix_mojibake(h) or h
    return h


def header_candidate(header: str, snapshot: Snapshot, synonyms: dict) -> tuple[str | None, float, str]:
    h = norm_key(_clean_header(header))
    if not h:
        return None, 0.0, "empty_header"
    idx = snapshot.label_index()
    if h in idx:
        return idx[h], 0.99, "exact"
    for prop, syns in synonyms.items():
        if prop.startswith("_") or prop not in snapshot.props:
            continue
        if h in {norm_key(s) for s in syns}:
            return prop, 0.95, "synonym"
    best, best_len, tie = None, 0, False
    for prop, syns in synonyms.items():
        if prop.startswith("_") or prop not in snapshot.props:
            continue
        for s in syns:
            s = norm_key(s)
            if len(s) < 5 or s in SUBSTRING_STOP or s not in h:
                continue
            if len(s) > best_len:
                best, best_len, tie = prop, len(s), False
            elif len(s) == best_len and prop != best:
                tie = True
    if best and not tie:
        return best, 0.80, "synonym_substring"
    return None, 0.0, "ambiguous_substring" if tie else "no_match"


def map_headers(headers: list[str], columns: list[list[str]], snapshot: Snapshot, synonyms: dict, aliases: dict,
                policy: dict, model=None, log=None) -> list[dict]:
    min_conf = policy["mapping_min_confidence"]
    out = []
    for i, h in enumerate(headers):
        d = {"index": i, "header": h, "target": None, "confidence": 0.0, "method": "none", "status": "unmapped",
             "reason": ""}
        if screen(h):
            d.update(reason="INJECTION_TEXT in header", status="held", method="quarantined")
        else:
            t, c, how = header_candidate(h, snapshot, synonyms)
            if t and c >= min_conf:
                d.update(target=t, confidence=c, method=how, status="mapped")
            else:
                d["reason"] = how
        out.append(d)

    taken = lambda: {d["target"] for d in out if d["target"]}  # noqa: E731
    # 4. value evidence for unresolved headers
    for d in out:
        if d["target"] or d["status"] == "held":
            continue
        col = columns[d["index"]]
        cands = []
        for prop in snapshot.props:
            if prop in taken():
                continue
            k = prop_kind(snapshot, prop)
            if k == "enum" and any(v.strip() for v in col) and fit(snapshot, prop, col, aliases) >= 0.8:
                cands.append(prop)
            elif k == "email" and fit(snapshot, prop, col, aliases) >= 0.9 and any(v.strip() for v in col):
                cands.append(prop)
        if len(cands) == 1:
            d.update(target=cands[0], confidence=0.80, method="value_evidence", status="mapped", reason="")

    # 5. optional model proposals (held for review, never auto-mapped)
    unresolved = [d for d in out if not d["target"] and d["status"] != "held"]
    if model is not None and unresolved:
        from .ai import propose_mappings
        props = propose_mappings(model, unresolved, columns, snapshot, taken(), policy, log=log)
        for d in unresolved:
            p = props.get(d["header"])
            if p:
                d.update(target=p["target"], confidence=p["confidence"], method="model", status="held",
                         reason="MODEL_MAPPING_NEEDS_REVIEW")

    # content checks: swapped columns and type mismatches
    mapped = [d for d in out if d["target"] and d["method"] != "model"]
    fits = {d["index"]: fit(snapshot, d["target"], columns[d["index"]], aliases) for d in mapped}
    done = set()
    for a in mapped:
        if a["index"] in done or fits[a["index"]] >= 0.5:
            continue
        partner = None
        for b in mapped:
            if b is a or b["index"] in done:
                continue
            if (fit(snapshot, b["target"], columns[a["index"]], aliases) >= 0.8
                    and fit(snapshot, a["target"], columns[b["index"]], aliases) >= 0.8 and fits[b["index"]] < 0.5):
                partner = b
                break
        if partner:
            ta, tb = a["target"], partner["target"]
            a.update(target=tb, confidence=0.7, method="swap_detected", status="held",
                     reason=f"SWAPPED_COLUMNS with '{partner['header']}'")
            partner.update(target=ta, confidence=0.7, method="swap_detected", status="held",
                           reason=f"SWAPPED_COLUMNS with '{a['header']}'")
            done |= {a["index"], partner["index"]}
        else:
            a.update(status="held", reason=f"TYPE_MISMATCH: values do not fit {a['target']} ({fits[a['index']]:.0%})")
            done.add(a["index"])

    # duplicates: keep the highest confidence column per target
    by_target = {}
    for d in out:
        if d["target"] and d["status"] == "mapped":
            by_target.setdefault(d["target"], []).append(d)
    for tgt, ds in by_target.items():
        if len(ds) < 2:
            continue
        ds.sort(key=lambda x: -x["confidence"])
        tie = ds[0]["confidence"] == ds[1]["confidence"]
        for d in (ds if tie else ds[1:]):
            d.update(status="held", target=None, reason=f"DUPLICATE_TARGET {tgt}")
    return out


# ---------------------------------------------------------------- baseline
def baseline_map(headers: list[str], snapshot: Snapshot, cutoff: float = 0.6) -> list[dict]:
    """Fuzzy string-match mapping (difflib) against property names and labels. No value checks."""
    names = {}
    for n, p in snapshot.props.items():
        names[n.lower()] = n
        names[p["label"].lower()] = n
    out = []
    for i, h in enumerate(headers):
        m = difflib.get_close_matches(h.strip().lower(), list(names), n=1, cutoff=cutoff)
        out.append({"index": i, "header": h, "target": names[m[0]] if m else None,
                    "confidence": round(difflib.SequenceMatcher(None, h.lower(), m[0]).ratio(), 2) if m else 0.0,
                    "method": "difflib", "status": "mapped" if m else "unmapped", "reason": ""})
    return out


def baseline_value(snapshot: Snapshot, prop: str, raw: str, cutoff: float = 0.6) -> str | None:
    """Baseline picklist handling: fuzzy-match the value to an option; pass it through if nothing is close."""
    if not snapshot.is_enum(prop) or not raw.strip():
        return raw
    labels = {}
    for o in snapshot.options(prop):
        labels[o["value"].lower()] = o["value"]
        labels[o["label"].lower()] = o["value"]
    m = difflib.get_close_matches(raw.strip().lower(), list(labels), n=1, cutoff=cutoff)
    return labels[m[0]] if m else raw


def dumps(decisions: list[dict]) -> str:
    return json.dumps(decisions, indent=2)


__all__ = ["map_headers", "baseline_map", "baseline_value", "fit", "prop_kind", "header_candidate", "is_email"]
