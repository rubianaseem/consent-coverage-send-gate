"""Lifecycle requests: rules with an empty from-stage, and placement of new lifecycle options in funnel order.

Slice 1 treats a rule with no from-stage as 'any -> X' and rates it low (LIFECYCLE_FORWARD_RULE) even when X is earlier than
where many records already sit. Here an empty from-stage is expanded against the records in the current CRM export:
every record whose stage is later in the funnel than X would move backwards, which HubSpot's import tool refuses to do
(doc:hubspot-lifecycle-bulk) but a workflow can. New lifecycle options must declare where they go ('after'); an undeclared or
unknown placement is not guessed. Placement beyond the customer stage changes every 'customer or later' report and is high.
"""
from __future__ import annotations

from ccp.changes import SEV, evaluate_request
from ccp.schema import Snapshot

NEW_SEV = {
    "LIFECYCLE_ANY_FROM_REGRESSES": "high", "LIFECYCLE_ANY_FROM_RULE": "medium", "LIFECYCLE_OPTION_UNPLACED": "high",
    "LIFECYCLE_PLACEMENT_UNKNOWN": "blocker", "LIFECYCLE_OPTION_AFTER_CUSTOMER": "high", "LIFECYCLE_OPTION_PLACED": "medium",
    "LIFECYCLE_RULE_REGRESSES_NEW_ORDER": "high",
}


def f(code, detail="", prop="lifecyclestage"):
    return {"code": code, "severity": NEW_SEV[code], "row": None, "property": prop, "detail": detail}


def proposed_order(order: list[str], options: list[dict]) -> tuple[list[str], list[str]]:
    """Insert each declared option after its 'after' stage. Returns (new order, problems)."""
    new, problems = list(order), []
    for o in options:
        after = (o.get("after") or "").strip()
        if not after:
            problems.append(f"UNPLACED {o.get('value')}")
        elif after not in new:
            problems.append(f"UNKNOWN {o.get('value')} after {after}")
        else:
            new.insert(new.index(after) + 1, o["value"])
    return new, problems


def evaluate(req: dict, snapshot: Snapshot, records: dict, policy: dict, policy2: dict) -> dict:
    res = evaluate_request(req, snapshot, records, policy)
    fs = res["findings"]
    order = snapshot.lifecycle_order
    if req.get("kind") == "lifecycle_rule":
        frm, to = (req.get("from_stage") or "").strip(), (req.get("to_stage") or "").strip()
        if not frm and to in order:
            later = {s: sum(1 for r in records.values() if r.get("lifecyclestage") == s) for s in order[order.index(to) + 1:]}
            n = sum(later.values())
            if n:
                fs.append(f("LIFECYCLE_ANY_FROM_REGRESSES",
                            f"rule has no from-stage; {n} of {len(records)} records sit later than {to} ({', '.join(f'{k} {v}' for k, v in later.items() if v)}) and would move backwards"))
            else:
                fs.append(f("LIFECYCLE_ANY_FROM_RULE", f"rule has no from-stage; no record is later than {to} today, but future records are not bounded"))
    if req.get("kind") == "add_options" and req.get("property") == "lifecyclestage":
        opts = [o for o in (req.get("options") or []) if isinstance(o, dict)]
        new_order, problems = proposed_order(order, opts)
        res["proposed_order"] = new_order
        cust = policy2["customer_stage"]
        for o in opts:
            after = (o.get("after") or "").strip()
            if not after:
                fs.append(f("LIFECYCLE_OPTION_UNPLACED", f"option '{o.get('value')}' has no declared position; add 'after': <stage>"))
            elif after not in new_order:
                fs.append(f("LIFECYCLE_PLACEMENT_UNKNOWN", f"option '{o.get('value')}' is placed after '{after}', which is not a lifecycle stage"))
            elif cust in order and order.index(after) >= order.index(cust):
                fs.append(f("LIFECYCLE_OPTION_AFTER_CUSTOMER", f"option '{o.get('value')}' goes after {after}, beyond the {cust} stage; reports using '{cust} or later' change"))
            else:
                nxt = new_order[new_order.index(o["value"]) + 1] if new_order.index(o["value"]) + 1 < len(new_order) else "(end)"
                fs.append(f("LIFECYCLE_OPTION_PLACED", f"option '{o.get('value')}' inserted between {after} and {nxt}; review rules and reports that use stage ranges"))
        for rule in req.get("rules") or []:
            a, b = rule.get("from_stage"), rule.get("to_stage")
            if a in new_order and b in new_order and new_order.index(b) < new_order.index(a):
                fs.append(f("LIFECYCLE_RULE_REGRESSES_NEW_ORDER", f"rule {a} -> {b} moves backwards in the new order"))
        for op in res["ops"]:
            if op["kind"] == "add_options":
                op["placement"] = {o["value"]: o.get("after") for o in opts}
        if any(x["severity"] == "blocker" for x in fs):
            res["ops"] = []
    return res


__all__ = ["evaluate", "proposed_order", "SEV"]
