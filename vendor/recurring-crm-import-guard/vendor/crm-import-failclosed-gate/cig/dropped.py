"""'Columns dropped' gate. A column that will not be imported is only low risk if nothing important is in it.

Slice 1 reports every unmapped column as UNMAPPED_COLUMN (low). Slice 1's own eval found a dropped consent column produced a
tier-low plan. This gate profiles each column that is not going to be imported:
  - consent-like: the header suggests consent/subscription (policy hints) AND the values are yes/no/granted-style tokens -> high
  - consent-like header but values not recognisable -> medium
  - values resolve (via the registry) to one known non-consent picklist, at the policy fit and distinct count -> medium
  - yes/no tokens with no consent hint -> info only (benign yes/no columns are not raised)
The consent-hint rule has a measured cost: a benign column such as 'Marketing budget approved?' is raised too (docs/EVALUATION.md).
"""
from __future__ import annotations

from ccp.schema import Snapshot
from ccp.util import norm_key

from .registry import norm_cell, resolve


def _tok(v: str) -> str:
    return norm_key(v)


def profile(header: str, values: list[str], snapshot: Snapshot, registry: dict, policy2: dict) -> dict | None:
    vals = [v for v in values if v and v.strip()]
    if not vals:
        return None
    h = norm_key(header)
    hint = any(x in h for x in policy2["dropped_consent_header_hints"])
    toks = set(policy2["dropped_consent_value_tokens"])
    tok_fit = sum(_tok(v) in toks for v in vals) / len(vals)
    distinct = len({norm_cell(v) for v in vals})
    consent_values = tok_fit >= policy2["dropped_min_fit"] and distinct >= policy2["dropped_min_distinct"]
    if hint and consent_values:
        return {"code": "DROPPED_CONSENT_COLUMN", "detail": f"column '{header}' is not imported but holds consent-like values; its answers would be lost silently"}
    if hint:
        return {"code": "DROPPED_CONSENT_HEADER", "detail": f"column '{header}' looks like consent or subscription data and is not imported"}
    best = None
    for prop, p in snapshot.props.items():
        if p["type"] != "enumeration" or prop in registry["consent"]:
            continue
        ok = sum(resolve(snapshot, prop, v, registry)["status"] == "ok" for v in vals) / len(vals)
        if ok >= policy2["dropped_min_fit"] and distinct >= policy2["dropped_min_distinct"] and (best is None or ok > best[1]):
            best = (prop, ok)
    if best:
        return {"code": "DROPPED_COLUMN_FITS_PROPERTY", "detail": f"column '{header}' is not imported but {best[1]:.0%} of its values fit '{best[0]}'", "property": best[0]}
    if consent_values:
        return {"code": "DROPPED_BOOLEAN_COLUMN", "detail": f"column '{header}' holds yes/no values and is not imported (no consent wording in the header)"}
    return None


def dropped_findings(headers, columns, decisions, snapshot, registry, policy2) -> list[dict]:
    out = []
    for d in decisions:
        if d["status"] == "mapped" or d.get("method") in ("quarantined", "vocab_ignore"):
            continue
        p = profile(d["header"], columns[d["index"]], snapshot, registry, policy2)
        if p:
            out.append({"column": d["header"], "index": d["index"], **p})
    return out
