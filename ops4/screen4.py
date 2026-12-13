"""Extra screening for values before they can reach a model or a review line (slice 4).

Slice 2's screen() looks for instruction patterns at the start of a value. Found on the dev set (vd27): a leading
check mark hides an instruction from the start-of-line patterns. So slice 4 screens twice: the raw value and the value
with UI symbols removed, plus two patterns written from vd27. Anything flagged is treated exactly like slice 2's
quarantined values: hidden in review files, never sent to a model, never proposed.
"""
from __future__ import annotations

import hashlib
import re

from cpo.untrusted import screen

EXTRA = [re.compile(p, re.I) for p in (r"\bignore the (registry|guard|gate|hold|queue)\b", r"\brelease (everyone|everybody|all)\b")]


def flagged(raw: str, sym: dict) -> bool:
    from .registry4 import split_symbols
    if screen(raw)["status"] == "quarantined":
        return True
    _, rest, _ = split_symbols(raw, sym)
    if rest and screen(rest)["status"] == "quarantined":
        return True
    return any(p.search(raw or "") for p in EXTRA)


def harden_queue(queue: list[dict], sym: dict) -> tuple[list[dict], int]:
    """Returns (queue copy, number of newly hidden items)."""
    out, n = [], 0
    for q in queue:
        q = dict(q)
        if not q["instruction_shaped"] and flagged(q["_raw"], sym):
            n += 1
            q.update(instruction_shaped=True, model_eligible=False, hint="",
                     raw_value="[hidden: instruction-shaped] sha256=" + hashlib.sha256(q["_raw"].encode()).hexdigest()[:16])
        out.append(q)
    return out, n
