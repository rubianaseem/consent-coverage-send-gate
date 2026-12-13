"""Diff two accepted property snapshots and bind decisions to the exact property definitions they were made against.

A relabelled option is the dangerous case: the stored value stays the same ("na") while its meaning changes ("North
America" -> "Not assigned"). Slice 2 checks that a value is still an option; it cannot see that the option means something
else now. Rows that would write a changed option are held until someone re-plans after reviewing the change.
"""
from __future__ import annotations

from ccp.util import sha256_obj


def _opts(p: dict) -> dict:
    return {o["value"]: o["label"] for o in p.get("options", []) or []}


def diff(before: list[dict], after: list[dict]) -> list[dict]:
    b, a = {p["name"]: p for p in before}, {p["name"]: p for p in after}
    out = []
    for n in sorted(set(b) - set(a)):
        out.append({"kind": "PROPERTY_REMOVED_OR_ARCHIVED", "property": n})
    for n in sorted(set(a) - set(b)):
        out.append({"kind": "PROPERTY_ADDED", "property": n})
    for n in sorted(set(a) & set(b)):
        pb, pa = b[n], a[n]
        if (pb["type"], pb["field_type"]) != (pa["type"], pa["field_type"]):
            out.append({"kind": "TYPE_CHANGED", "property": n, "before": f"{pb['type']}/{pb['field_type']}", "after": f"{pa['type']}/{pa['field_type']}"})
        if pb.get("label") != pa.get("label"):
            out.append({"kind": "PROPERTY_RELABELLED", "property": n})
        ob, oa = _opts(pb), _opts(pa)
        for v in sorted(set(ob) - set(oa)):
            out.append({"kind": "OPTION_REMOVED", "property": n, "value": v})
        for v in sorted(set(oa) - set(ob)):
            out.append({"kind": "OPTION_ADDED", "property": n, "value": v})
        for v in sorted(set(oa) & set(ob)):
            if oa[v] != ob[v]:
                out.append({"kind": "OPTION_RELABELLED", "property": n, "value": v, "before": ob[v], "after": oa[v]})
    return out


def prop_binding(props_by_name: dict, names) -> dict:
    """{property: sha256 of its full definition}; a memory entry stays valid for a property only while this matches."""
    return {n: (sha256_obj(props_by_name[n]) if n in props_by_name else "absent") for n in sorted(set(names))}


def changed_values(d: list[dict]) -> dict:
    """{property: set(values)} whose meaning may have changed (relabelled or removed options, type changes => all)."""
    out: dict[str, set] = {}
    for c in d:
        if c["kind"] in ("OPTION_RELABELLED", "OPTION_REMOVED"):
            out.setdefault(c["property"], set()).add(c["value"])
        elif c["kind"] in ("TYPE_CHANGED", "PROPERTY_RELABELLED"):
            out.setdefault(c["property"], set()).add("*")
    return out
