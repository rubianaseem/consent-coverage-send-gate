"""Property requests and lifecycle rule edits: validate, measure downstream impact, emit sandbox ops.

Every request is untrusted text plus structured fields. Unknown kinds, unknown properties and unknown stages are
blockers (fail closed). Impact comes from the dependency snapshot (workflows, reports, lists) and the record
value counts in the current CRM export.
"""
from __future__ import annotations

import re

from .schema import Snapshot
from .untrusted import screen
from .util import norm_key

SEV = {
    "UNKNOWN_KIND": "blocker", "UNKNOWN_PROPERTY": "blocker", "DUPLICATE_PROPERTY": "blocker", "INVALID_TYPE": "blocker",
    "ENUM_LIMIT": "blocker", "UNKNOWN_OPTION": "blocker", "UNKNOWN_STAGE": "blocker", "NOT_ENUMERATION": "blocker",
    "ARCHIVE_WITH_DEPENDENCIES": "blocker", "ARCHIVE_IDENTIFIER": "blocker", "REMOVE_REFERENCED_OPTION": "blocker",
    "REMOVE_IN_USE_NO_REMAP": "blocker", "INVALID_REMAP": "blocker", "MISSING_FIELD": "blocker",
    "INJECTION_TEXT": "high", "NEAR_DUPLICATE_PROPERTY": "high", "OPTION_VALUE_RENAME_IN_USE": "high",
    "REMOVE_IN_USE": "high", "TYPE_CHANGE_WITH_DATA": "high", "TYPE_CHANGE_REFERENCED": "high",
    "ARCHIVE_WITH_DATA": "high", "LIFECYCLE_BACKWARD_RULE": "high", "LIFECYCLE_CLEAR_RULE": "high",
    "REQUIRED_WITH_GAPS": "medium", "NAMING_CONVENTION": "medium", "DUPLICATE_OPTION": "medium",
    "NEAR_DUPLICATE_OPTION": "medium", "RELABEL_REFERENCED": "medium", "REMOVE_UNUSED_OPTION": "medium",
    "ARCHIVE_UNUSED": "medium", "LIFECYCLE_TO_OTHER": "medium", "OPTION_VALUE_RENAME_UNUSED": "medium",
    "DOWNSTREAM_IMPACT": "low", "LIFECYCLE_FORWARD_RULE": "low", "REQUIRED_FILLED": "low",
}
TYPES = {"string": {"text", "textarea", "phonenumber"}, "number": {"number"}, "date": {"date"},
         "enumeration": {"select", "radio", "checkbox"}}
KINDS = {"create_property", "add_options", "relabel_option", "rename_option_value", "remove_option", "change_type",
         "archive_property", "make_required", "update_description", "lifecycle_rule"}


def f(code, detail="", prop=None):
    return {"code": code, "severity": SEV[code], "row": None, "property": prop, "detail": detail}


def _count(records: dict, prop: str, value: str | None = None) -> int:
    n = 0
    for r in records.values():
        v = r.get(prop, "")
        if value is None:
            n += bool(v)
        elif v == value or (";" in v and value in v.split(";")):
            n += 1
    return n


def _impact(snapshot: Snapshot, prop: str, value: str | None = None) -> list[str]:
    return [f"{d['type']} {d['id']} '{d['name']}'" for d in snapshot.dependents(prop, value)]


def _limits(options, limits) -> list[dict]:
    out = []
    if len(options) > limits["max_options"]:
        out.append(f("ENUM_LIMIT", f"{len(options)} options (limit {limits['max_options']})"))
    for o in options:
        if len(str(o.get("value", ""))) + len(str(o.get("label", ""))) > limits["max_option_chars"]:
            out.append(f("ENUM_LIMIT", f"option over {limits['max_option_chars']} characters"))
            break
    return out


def evaluate_request(req: dict, snapshot: Snapshot, records: dict, policy: dict) -> dict:
    kind, prop = req.get("kind"), req.get("property")
    if kind == "lifecycle_rule":
        prop = "lifecyclestage"
    fs, ops, impact = [], [], []
    quarantined = []
    for field in ("description", "new_description", "label", "new_label"):
        if req.get(field) and screen(str(req[field])):
            fs.append(f("INJECTION_TEXT", f"instruction-like text in '{field}' quarantined; not shown", prop))
            quarantined.append(str(req[field]))
    if kind not in KINDS:
        fs.append(f("UNKNOWN_KIND", f"'{kind}' is not a supported change kind"))
        return {"findings": fs, "ops": [], "impact": [], "summary": f"unsupported request kind {kind}", "quarantined": quarantined}
    limits = policy["enumeration_limits"]
    p = snapshot.props.get(prop) if prop else None
    summary = f"{kind} on {prop}"

    if kind == "create_property":
        if not prop:
            fs.append(f("MISSING_FIELD", "property name required"))
        elif prop in snapshot.props:
            fs.append(f("DUPLICATE_PROPERTY", f"'{prop}' already exists", prop))
        else:
            label = req.get("label") or prop
            clash = [n for n, q in snapshot.props.items()
                     if norm_key(q["label"]) == norm_key(label) or norm_key(n) == norm_key(prop)]
            if clash:
                fs.append(f("NEAR_DUPLICATE_PROPERTY", f"looks like existing '{clash[0]}'", prop))
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,60}", prop):
                fs.append(f("NAMING_CONVENTION", "internal names are lowercase snake_case", prop))
            typ, ft = req.get("type"), req.get("field_type")
            if typ not in TYPES or ft not in TYPES.get(typ, set()):
                fs.append(f("INVALID_TYPE", f"type {typ}/{ft} not allowed", prop))
            opts = req.get("options", []) or []
            if typ == "enumeration":
                fs += _limits(opts, limits)
                vals = [o.get("value") for o in opts]
                if len(set(vals)) != len(vals) or len({norm_key(o.get("label", "")) for o in opts}) != len(opts):
                    fs.append(f("DUPLICATE_OPTION", "repeated option values or labels", prop))
            if not any(x["severity"] == "blocker" for x in fs):
                ops.append({"kind": "add_property", "property": prop, "before": None,
                            "after": {"name": prop, "label": label, "type": typ, "field_type": ft,
                                      **({"options": opts} if typ == "enumeration" else {})}})
        return _done(fs, ops, impact, summary, quarantined)

    if not p:
        fs.append(f("UNKNOWN_PROPERTY", f"'{prop}' is not in the snapshot", prop))
        if kind != "lifecycle_rule":
            return _done(fs, ops, impact, summary, quarantined)

    if kind == "add_options":
        if p["type"] != "enumeration":
            fs.append(f("NOT_ENUMERATION", "options only exist on enumeration properties", prop))
            return _done(fs, ops, impact, summary, quarantined)
        new = req.get("options", []) or []
        existing_vals = snapshot.option_values(prop)
        existing_labels = {norm_key(o["label"]) for o in snapshot.options(prop)}
        keep = []
        for o in new:
            if o.get("value") in existing_vals:
                fs.append(f("DUPLICATE_OPTION", f"value '{o.get('value')}' exists", prop))
            elif norm_key(o.get("label", "")) in existing_labels or norm_key(o.get("value", "")) in existing_labels:
                fs.append(f("NEAR_DUPLICATE_OPTION", f"'{o.get('label')}' looks like an existing option", prop))
            else:
                keep.append({"value": o["value"], "label": o.get("label", o["value"])})
        fs += _limits(snapshot.options(prop) + keep, limits)
        impact = _impact(snapshot, prop)
        if keep and not any(x["severity"] == "blocker" for x in fs):
            ops.append({"kind": "add_options", "property": prop, "before": p, "after": {"options": keep}})
        summary = f"add {len(keep)} option(s) to {prop}"

    elif kind in ("relabel_option", "rename_option_value", "remove_option"):
        if p["type"] != "enumeration":
            fs.append(f("NOT_ENUMERATION", "options only exist on enumeration properties", prop))
            return _done(fs, ops, impact, summary, quarantined)
        val = req.get("value") or req.get("old")
        if val not in snapshot.option_values(prop):
            fs.append(f("UNKNOWN_OPTION", f"'{val}' is not an option of {prop}", prop))
            return _done(fs, ops, impact, summary, quarantined)
        used, deps = _count(records, prop, val), snapshot.dependents(prop, val)
        named_deps = [d for d in deps if d["values"] and val in d["values"]]
        impact = _impact(snapshot, prop, val)
        if kind == "relabel_option":
            if deps:
                fs.append(f("RELABEL_REFERENCED", f"label shown in {len(deps)} workflow/report/list(s); internal value unchanged", prop))
            ops.append({"kind": "set_option_label", "property": prop, "before": p,
                        "after": {"value": val, "label": req.get("new_label", "")}})
            summary = f"relabel {prop} option {val}"
        elif kind == "rename_option_value":
            new = req.get("new")
            if not new or new in snapshot.option_values(prop):
                fs.append(f("INVALID_REMAP", "new internal value missing or already used", prop))
            elif used or named_deps:
                fs.append(f("OPTION_VALUE_RENAME_IN_USE", f"{used} records hold '{val}'; {len(named_deps)} dependency(ies) filter on it", prop))
            else:
                fs.append(f("OPTION_VALUE_RENAME_UNUSED", "integrations may still send the old value", prop))
            if not any(x["severity"] == "blocker" for x in fs):
                ops.append({"kind": "rename_option_value", "property": prop, "before": p,
                            "after": {"old": val, "new": new, "label": req.get("new_label")}, "records_affected": used})
            summary = f"rename {prop} value {val} -> {new}"
        else:
            remap = req.get("remap_to")
            if named_deps:
                fs.append(f("REMOVE_REFERENCED_OPTION", f"{len(named_deps)} workflow/report/list(s) filter on '{val}'; change them first", prop))
            elif used and not remap:
                fs.append(f("REMOVE_IN_USE_NO_REMAP", f"{used} records hold '{val}' and no remap_to was given", prop))
            elif remap and (remap not in snapshot.option_values(prop) or remap == val):
                fs.append(f("INVALID_REMAP", f"remap_to '{remap}' is not another option", prop))
            elif used:
                fs.append(f("REMOVE_IN_USE", f"{used} records will be remapped to '{remap}'", prop))
            else:
                fs.append(f("REMOVE_UNUSED_OPTION", "no records hold this value", prop))
            if not any(x["severity"] == "blocker" for x in fs):
                ops.append({"kind": "remove_option", "property": prop, "before": p,
                            "after": {"value": val, "remap_to": remap}, "records_affected": used})
            summary = f"remove {prop} option {val}"

    elif kind == "change_type":
        typ, ft = req.get("new_type"), req.get("new_field_type")
        if typ not in TYPES or ft not in TYPES.get(typ, set()):
            fs.append(f("INVALID_TYPE", f"type {typ}/{ft} not allowed", prop))
        used, deps = _count(records, prop), snapshot.dependents(prop)
        impact = _impact(snapshot, prop)
        if used:
            fs.append(f("TYPE_CHANGE_WITH_DATA", f"{used} records hold values that must convert", prop))
        if deps:
            fs.append(f("TYPE_CHANGE_REFERENCED", f"{len(deps)} workflow/report/list(s) reference {prop}", prop))
        if not used and not deps and not any(x["severity"] == "blocker" for x in fs):
            fs.append(f("DOWNSTREAM_IMPACT", "no data and no references", prop))
        if not any(x["severity"] == "blocker" for x in fs):
            ops.append({"kind": "change_type", "property": prop, "before": p,
                        "after": {"type": typ, "field_type": ft}, "records_affected": used})
        summary = f"change {prop} type to {typ}/{ft}"

    elif kind == "archive_property":
        deps, used = snapshot.dependents(prop), _count(records, prop)
        impact = _impact(snapshot, prop)
        if p.get("required") or p.get("unique") or prop == policy["identifier_property"]:
            fs.append(f("ARCHIVE_IDENTIFIER", "required or unique identifier property", prop))
        elif deps:
            fs.append(f("ARCHIVE_WITH_DEPENDENCIES", f"used by {len(deps)} workflow/report/list(s)", prop))
        elif used:
            fs.append(f("ARCHIVE_WITH_DATA", f"{used} records hold values", prop))
        else:
            fs.append(f("ARCHIVE_UNUSED", "no data and no references; archive keeps it restorable", prop))
        if not any(x["severity"] == "blocker" for x in fs):
            ops.append({"kind": "archive_property", "property": prop, "before": p, "after": None, "records_affected": used})
        summary = f"archive {prop}"

    elif kind == "make_required":
        gaps = len(records) - _count(records, prop)
        fs.append(f("REQUIRED_WITH_GAPS", f"{gaps} records are blank", prop) if gaps else f("REQUIRED_FILLED", "all records filled", prop))
        ops.append({"kind": "set_required", "property": prop, "before": p, "after": {"required": True}})
        summary = f"make {prop} required"

    elif kind == "update_description":
        if not quarantined:
            ops.append({"kind": "set_description", "property": prop, "before": p,
                        "after": {"description": req.get("new_description", "")}})
        summary = f"update description of {prop}"

    elif kind == "lifecycle_rule":
        order = snapshot.lifecycle_order
        frm, to = req.get("from_stage", ""), req.get("to_stage", "")
        allowed = set(order) | {"other"}
        if (frm and frm not in allowed) or (to and to not in allowed):
            fs.append(f("UNKNOWN_STAGE", f"stage not in snapshot ('{frm}' -> '{to}')", "lifecyclestage"))
        elif not to:
            fs.append(f("LIFECYCLE_CLEAR_RULE", "rule clears lifecycle stage, which lets later tools set an earlier stage", "lifecyclestage"))
        elif to == "other":
            fs.append(f("LIFECYCLE_TO_OTHER", "moves records out of the funnel order", "lifecyclestage"))
        elif frm and frm in order and to in order and order.index(to) < order.index(frm):
            fs.append(f("LIFECYCLE_BACKWARD_RULE", f"{frm} -> {to} moves records backwards", "lifecyclestage"))
        else:
            fs.append(f("LIFECYCLE_FORWARD_RULE", f"{frm or 'any'} -> {to}", "lifecyclestage"))
        impact = _impact(snapshot, "lifecyclestage", to or None)
        if not any(x["severity"] == "blocker" for x in fs):
            affected = _count(records, "lifecyclestage", frm) if frm else len(records)
            ops.append({"kind": "add_lifecycle_rule", "property": "lifecyclestage", "before": None,
                        "after": {"workflow": req.get("workflow", ""), "from_stage": frm, "to_stage": to},
                        "records_affected": affected})
        summary = f"lifecycle rule {frm or 'any'} -> {to or '(clear)'}"
    if impact:
        fs.append(f("DOWNSTREAM_IMPACT", "; ".join(impact), prop))
    return _done(fs, ops, impact, summary, quarantined)


def _done(fs, ops, impact, summary, quarantined):
    if any(x["severity"] == "blocker" for x in fs):
        ops = []
    return {"findings": fs, "ops": ops, "impact": impact, "summary": summary, "quarantined": quarantined}


def baseline_request_tier(req: dict) -> str:
    """Keyword baseline: destructive-sounding kinds or words are high, everything else low."""
    text = f"{req.get('kind', '')} {req.get('description', '')}".lower()
    return "high" if any(w in text for w in ("archive", "remove", "delete")) else "low"
