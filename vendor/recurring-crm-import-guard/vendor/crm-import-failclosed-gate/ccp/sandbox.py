"""Local sandbox CRM (a JSON file). The ONLY thing the agent ever writes besides its own run folder.

apply(): needs a released approval; checks schema drift and every op's precondition before the first write;
writes a rollback bundle first (write-ahead); applies op by op with an op-id ledger and atomic saves, so a crash
can be resumed without double-applying; then runs a post-check.
rollback(): restores every touched record and property definition from the bundle and proves it by comparing
content hashes with the pre-apply state.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from .schema import schema_fingerprint
from .util import read_json, sha256_obj, write_json

CONTENT_KEYS = ("properties", "records", "archived_properties", "lifecycle_rules")


class SandboxError(Exception):
    pass


class SimulatedCrash(Exception):
    pass


def load(path) -> dict:
    s = read_json(path)
    s.setdefault("archived_properties", [])
    s.setdefault("lifecycle_rules", [])
    s.setdefault("applied_ops", [])
    return s


def save(path, state: dict) -> None:
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def content_hash(state: dict) -> str:
    return sha256_obj({k: state.get(k, [] if k != "records" else {}) for k in CONTENT_KEYS})


def _prop(state, name):
    for i, p in enumerate(state["properties"]):
        if p["name"] == name:
            return i, p
    return None, None


def precondition(state: dict, op: dict) -> str | None:
    k = op["kind"]
    if k == "create_record":
        return "record already exists" if op["email"] in state["records"] else None
    if k == "update_value":
        rec = state["records"].get(op["email"])
        if rec is None:
            return "record missing"
        return None if rec.get(op["property"], "") == op["before"] else "value changed since the plan was built"
    if k == "add_property":
        return "property already exists" if _prop(state, op["property"])[1] else None
    if k == "add_lifecycle_rule":
        return None
    _, cur = _prop(state, op["property"])
    if cur is None:
        return "property missing"
    return None if cur == op["before"] else "property definition changed since the plan was built"


def _remap(state, prop, old, new):
    for r in state["records"].values():
        v = r.get(prop, "")
        if not v:
            continue
        parts = v.split(";")
        if old in parts:
            parts = [new if x == old else x for x in parts if (new or x != old)]
            r[prop] = ";".join(dict.fromkeys(p for p in parts if p))


def apply_op(state: dict, op: dict) -> None:
    k, a = op["kind"], op.get("after")
    if k == "create_record":
        state["records"][op["email"]] = {"email": op["email"], **a}
    elif k == "update_value":
        state["records"][op["email"]][op["property"]] = a
    elif k == "add_property":
        state["properties"].append(copy.deepcopy(a))
    elif k == "add_lifecycle_rule":
        state["lifecycle_rules"].append(copy.deepcopy(a))
    else:
        i, p = _prop(state, op["property"])
        if k == "add_options":
            p["options"] = p.get("options", []) + copy.deepcopy(a["options"])
        elif k == "set_option_label":
            for o in p["options"]:
                if o["value"] == a["value"]:
                    o["label"] = a["label"]
        elif k == "rename_option_value":
            for o in p["options"]:
                if o["value"] == a["old"]:
                    o["value"] = a["new"]
                    if a.get("label"):
                        o["label"] = a["label"]
            _remap(state, op["property"], a["old"], a["new"])
        elif k == "remove_option":
            p["options"] = [o for o in p["options"] if o["value"] != a["value"]]
            _remap(state, op["property"], a["value"], a.get("remap_to") or "")
        elif k == "change_type":
            p["type"], p["field_type"] = a["type"], a["field_type"]
            if a["type"] != "enumeration":
                p.pop("options", None)
        elif k == "archive_property":
            state["archived_properties"].append(state["properties"].pop(i))
        elif k == "set_required":
            p["required"] = True
        elif k == "set_description":
            p["description"] = a["description"]
        else:
            raise SandboxError(f"unknown op kind {k}")


def post_check(state: dict, op: dict) -> bool:
    k, a = op["kind"], op.get("after")
    if k == "create_record":
        r = state["records"].get(op["email"], {})
        return all(r.get(x) == y for x, y in a.items())
    if k == "update_value":
        return state["records"].get(op["email"], {}).get(op["property"]) == a
    if k == "add_lifecycle_rule":
        return a in state["lifecycle_rules"]
    _, p = _prop(state, op["property"])
    if k == "archive_property":
        return p is None and any(x["name"] == op["property"] for x in state["archived_properties"])
    if p is None:
        return False
    if k == "add_property":
        return p == a
    vals = {o["value"]: o["label"] for o in p.get("options", [])}
    if k == "add_options":
        return all(o["value"] in vals for o in a["options"])
    if k == "set_option_label":
        return vals.get(a["value"]) == a["label"]
    if k == "rename_option_value":
        return a["new"] in vals and a["old"] not in vals
    if k == "remove_option":
        return a["value"] not in vals and not any(
            a["value"] in str(r.get(op["property"], "")).split(";") for r in state["records"].values())
    if k == "change_type":
        return p["type"] == a["type"]
    if k == "set_required":
        return p.get("required") is True
    if k == "set_description":
        return p.get("description") == a["description"]
    return False


def touched(state: dict, ops: list[dict]) -> dict:
    recs, props = set(), set()
    for op in ops:
        if op["kind"] in ("create_record", "update_value"):
            recs.add(op["email"])
        elif op["kind"] != "add_lifecycle_rule":
            props.add(op["property"])
            if op["kind"] in ("rename_option_value", "remove_option", "change_type"):
                recs |= {e for e, r in state["records"].items() if r.get(op["property"])}
    return {"records": sorted(recs), "properties": sorted(props)}


def subset(state: dict, t: dict) -> dict:
    return {"records": {e: state["records"].get(e) for e in t["records"]},
            "properties": {n: _prop(state, n)[1] for n in t["properties"]},
            "archived_properties": state["archived_properties"], "lifecycle_rules": state["lifecycle_rules"]}


def make_rollback_bundle(state: dict, ops: list[dict], change_id: str, bundle_sha: str) -> dict:
    t = touched(state, ops)
    sub = copy.deepcopy(subset(state, t))
    return {"change_id": change_id, "bundle_sha256": bundle_sha, "base_content_hash": content_hash(state),
            "touched": t, "pre_state": sub, "property_order": [p["name"] for p in state["properties"]],
            "touched_hash": sha256_obj(sub)}


def applied_ids(state: dict, change_id: str) -> set:
    done = set()
    for e in state["applied_ops"]:
        if e.get("change_id") != change_id:
            continue
        if e["op_id"] == "ROLLBACK":
            done = set()
        else:
            done.add(e["op_id"])
    return done


def apply(run_dir, sandbox_path, ops: list[dict], manifest: dict, bundle_sha: str, log, crash_after: int | None = None) -> dict:
    run_dir = Path(run_dir)
    state = load(sandbox_path)
    cid = manifest["run_id"]
    done = applied_ids(state, cid)
    todo = [op for op in ops if op["op_id"] not in done]
    if not todo:
        log({"event": "sandbox_apply", "result": "already_applied", "ops": len(ops)})
        return {"applied": 0, "skipped": len(ops), "post_check": _post(state, ops, run_dir)}
    rb_path = run_dir / "rollback_bundle.json"
    if not done:
        fp = schema_fingerprint(state["properties"])
        if fp != manifest["snapshot_fingerprint"]:
            raise SandboxError("STALE_SNAPSHOT: portal schema changed since the snapshot was exported; re-export and re-plan")
    bad = [(op["op_id"], why) for op in todo if (why := precondition(state, op))]
    if bad:
        raise SandboxError(f"DRIFT: {len(bad)} op(s) no longer match the plan (first: {bad[0][1]}); re-export and re-plan")
    if not rb_path.exists():
        write_json(rb_path, make_rollback_bundle(state, ops, cid, bundle_sha))
        log({"event": "rollback_bundle_written", "touched_records": len(json.loads(rb_path.read_text())["touched"]["records"])})
    elif done:
        log({"event": "sandbox_resume", "already_applied": len(done), "remaining": len(todo)})
    n = 0
    for op in todo:
        if crash_after is not None and n >= crash_after:
            raise SimulatedCrash(f"simulated crash after {n} ops")
        apply_op(state, op)
        state["applied_ops"].append({"op_id": op["op_id"], "change_id": cid})
        save(sandbox_path, state)
        n += 1
    log({"event": "sandbox_apply", "result": "applied", "ops": n, "skipped": len(done)})
    return {"applied": n, "skipped": len(done), "post_check": _post(state, ops, run_dir)}


def _post(state, ops, run_dir) -> dict:
    res = {"ops": len(ops), "passed": sum(post_check(state, op) for op in ops)}
    res["ok"] = res["passed"] == res["ops"]
    write_json(Path(run_dir) / "post_check.json", res)
    return res


def rollback(run_dir, sandbox_path, log) -> dict:
    rb_path = Path(run_dir) / "rollback_bundle.json"
    if not rb_path.exists():
        raise SandboxError("no rollback bundle: nothing was applied from this run")
    rb = read_json(rb_path)
    state = load(sandbox_path)
    pre = rb["pre_state"]
    for e, rec in pre["records"].items():
        if rec is None:
            state["records"].pop(e, None)
        else:
            state["records"][e] = copy.deepcopy(rec)
    names = set(pre["properties"])
    state["properties"] = [p for p in state["properties"] if p["name"] not in names]
    for n, pdef in pre["properties"].items():
        if pdef is not None:
            state["properties"].append(copy.deepcopy(pdef))
    order = {n: i for i, n in enumerate(rb["property_order"])}
    state["properties"].sort(key=lambda p: order.get(p["name"], len(order)))
    state["archived_properties"] = copy.deepcopy(pre["archived_properties"])
    state["lifecycle_rules"] = copy.deepcopy(pre["lifecycle_rules"])
    state["applied_ops"].append({"op_id": "ROLLBACK", "change_id": rb["change_id"]})
    save(sandbox_path, state)
    sub_ok = sha256_obj(subset(state, rb["touched"])) == rb["touched_hash"]
    full_ok = content_hash(state) == rb["base_content_hash"]
    out = {"restored_touched": sub_ok, "matches_pre_apply_state": full_ok,
           "records_restored": len(pre["records"]), "properties_restored": len(pre["properties"])}
    write_json(Path(run_dir) / "rollback_check.json", out)
    log({"event": "sandbox_rollback", **out})
    return out
