"""Header mapping beyond slice 1's synonym list: a sourced vocabulary of real-export header styles, value-checked.

Order: slice 1's mapper runs first (exact label, synonym, substring, value evidence). Then this layer:
  1. a vocabulary entry marked prop=null overrides a slice 1 mapping (known system or sensitive column);
  2. an unresolved header with a vocabulary hit is accepted only if the column's values fit the target (policy
     vocab_min_value_fit), otherwise it is HELD;
  3. a column slice 1 mapped by value evidence alone to a consent-type property is HELD (consent needs header evidence);
  4. two columns on one target: both held unless one is a sourced exact label.
Optional model proposals for what is still unresolved come back as PROPOSALS only (cig/proposals.py).
"""
from __future__ import annotations

from pathlib import Path

from ccp.mapping import fit, map_headers
from ccp.schema import Snapshot
from ccp.util import norm_key, read_json

from .registry import alias_dict

ROOT = Path(__file__).resolve().parent.parent


def load_vocab(root: Path = ROOT) -> dict:
    v = read_json(root / "config" / "header_vocab.json")
    return {norm_key(e["key"]): e for e in v["entries"]}


def detect_style(headers: list[str], vocab: dict) -> str:
    counts: dict[str, int] = {}
    for h in headers:
        e = vocab.get(norm_key(h))
        if e:
            counts[e["style"]] = counts.get(e["style"], 0) + 1
    return max(counts, key=counts.get) if counts else "unknown"


def map_headers_v2(headers, columns, snapshot: Snapshot, synonyms: dict, registry: dict, policy: dict, policy2: dict, vocab: dict,
                   log=None) -> tuple[list[dict], list[dict]]:
    """Returns (decisions, slice1_decisions). Decisions keep slice 1's shape plus 'source' and 'changed_from_slice1'."""
    aliases = alias_dict(registry)
    s1 = map_headers(headers, columns, snapshot, synonyms, aliases, policy, model=None, log=log)
    consent = set(policy2["consent_type_properties"])
    out = []
    for d, raw in zip(s1, headers):
        d = dict(d, source="slice1", changed_from_slice1="")
        e = vocab.get(norm_key(raw))
        if d["status"] == "held" and d["method"] == "quarantined":
            out.append(d)
            continue
        if e and e["prop"] is None:
            if d["target"] or d["status"] != "unmapped":
                d["changed_from_slice1"] = f"slice 1 had {d['status']} {d['target'] or ''}"
            d.update(target=None, status="unmapped", confidence=0.0, method="vocab_ignore", reason=f"KNOWN_COLUMN {e['reason']}", source=e["source"])
        elif d["status"] != "mapped":
            if e and e["prop"] in snapshot.props:
                f = fit(snapshot, e["prop"], columns[d["index"]], aliases)
                if f >= policy2["vocab_min_value_fit"]:
                    d.update(target=e["prop"], confidence=0.9, method="vocab", status="mapped", reason="", source=e["source"],
                             changed_from_slice1=f"slice 1 had {d['status']}")
                else:
                    d.update(status="held", method="vocab", reason=f"VOCAB_VALUE_MISMATCH values fit {e['prop']} at {f:.2f}", source=e["source"],
                             changed_from_slice1=f"slice 1 had {d['status']}")
        elif d["method"] == "value_evidence" and d["target"] in consent:
            d.update(status="held", reason="CONSENT_MAPPING_NEEDS_HEADER_EVIDENCE value evidence alone cannot map a consent property",
                     changed_from_slice1="slice 1 mapped by value evidence")
        out.append(d)
    # duplicate targets: hold all but a single exact-label column
    by_t: dict[str, list[dict]] = {}
    for d in out:
        if d["status"] == "mapped" and d["target"]:
            by_t.setdefault(d["target"], []).append(d)
    for t, ds in by_t.items():
        if len(ds) > 1:
            exact = [d for d in ds if d["method"] == "exact"]
            keep = exact[0] if len(exact) == 1 else None
            for d in ds:
                if d is not keep:
                    d.update(status="held", target=d["target"], reason=f"DUPLICATE_TARGET {t}")
    return out, s1
