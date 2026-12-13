"""Deterministic risk score and tier. The tier is set by the worst finding; the score is the weighted sum.

low = nothing needs a person beyond normal approval; medium/high = held items or review needed; blocked = cannot
be approved by anyone until the input or the portal is fixed. A model can never lower a tier.
"""
from __future__ import annotations

from collections import Counter

TIER_BY_SEVERITY = {"info": "low", "low": "low", "medium": "medium", "high": "high", "blocker": "blocked"}
ORDER = ["info", "low", "medium", "high", "blocker"]


def score(findings: list[dict], policy: dict) -> dict:
    w = policy["risk_weights"]
    sev = Counter(f["severity"] for f in findings)
    worst = max((f["severity"] for f in findings), key=ORDER.index, default="info")
    return {"score": sum(w[s] * n for s, n in sev.items()), "tier": TIER_BY_SEVERITY[worst],
            "by_severity": {s: sev.get(s, 0) for s in ORDER}, "by_code": dict(sorted(Counter(f["code"] for f in findings).items()))}
