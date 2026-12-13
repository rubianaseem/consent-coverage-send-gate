"""Change operations (the diff). Each op carries its 'before' state so drift is caught before apply,
and a content-derived op_id so retries, resumes and replays never apply an op twice."""
from __future__ import annotations

from .util import sha256_obj


def with_id(op: dict, change_id: str) -> dict:
    body = {k: v for k, v in op.items() if k != "op_id"}
    body["change_id"] = change_id
    return {"op_id": sha256_obj(body)[:16], **body}


def import_ops(rows: list[dict], existing: dict, change_id: str) -> list[dict]:
    ops = []
    for r in rows:
        if r["status"] != "ready":
            continue
        email, vals = r["email"], r["values"]
        cur = existing.get(email)
        if cur is None:
            ops.append(with_id({"kind": "create_record", "email": email, "row": r["row"], "before": None,
                                "after": dict(sorted(vals.items()))}, change_id))
            continue
        for prop, new in sorted(vals.items()):
            if prop == "email":
                continue
            old = cur.get(prop, "")
            if new != old:
                ops.append(with_id({"kind": "update_value", "email": email, "row": r["row"], "property": prop,
                                    "before": old, "after": new}, change_id))
    return ops
