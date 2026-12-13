"""Audience spec contract (spec.v1) and the deterministic SQL compiler.

A spec is data, never SQL. Every field, operator and value is checked against config/schema.json before
anything is compiled, and values are bound as parameters, so a model (or a brief) can't smuggle SQL in.
The same spec always compiles to the same SQL text, so the SQL hash in the send-plan bundle is stable.

NULL rules (documented because they change who is in a segment):
  - include conditions never match NULL: a company with no employee count fails `employees gte 200`.
  - exclude conditions treat NULL as "not excluded" (COALESCE(..., FALSE)).
"""
from __future__ import annotations

from .util import canonical_json, sha256_bytes

SPEC_VERSION = "spec.v1"


class SpecError(Exception):
    pass


def validate_spec(spec, schema: dict) -> list[str]:
    p: list[str] = []
    if not isinstance(spec, dict):
        return ["spec is not an object"]
    if spec.get("version") != SPEC_VERSION:
        p.append(f"version must be {SPEC_VERSION}")
    extra = set(spec) - {"version", "include", "exclude", "source", "notes"}
    if extra:
        p.append(f"unknown keys: {sorted(extra)}")
    inc, exc = spec.get("include"), spec.get("exclude", [])
    if not isinstance(inc, list) or not inc:
        p.append("include must be a non-empty list")
        inc = []
    if not isinstance(exc, list):
        p.append("exclude must be a list")
        exc = []
    for side, conds in (("include", inc), ("exclude", exc)):
        for i, c in enumerate(conds):
            p += [f"{side}[{i}]: {x}" for x in _check_cond(c, schema)]
    return p


def _check_cond(c, schema) -> list[str]:
    if not isinstance(c, dict):
        return ["condition is not an object"]
    f = schema["fields"].get(c.get("field"))
    if f is None:
        return [f"unknown field {c.get('field')!r}"]
    if c.get("op") not in f["ops"]:
        return [f"op {c.get('op')!r} not allowed for {c['field']}"]
    allowed_keys = {"field", "op", "values", "value", "event_id"}
    if set(c) - allowed_keys:
        return [f"unknown condition keys {sorted(set(c) - allowed_keys)}"]
    t = f["type"]
    if t == "enum":
        v = c.get("values")
        if not isinstance(v, list) or not v:
            return ["values must be a non-empty list"]
        bad = [x for x in v if x not in f["values"]]
        return [f"values not in picklist: {bad}"] if bad else []
    if t == "int":
        v = c.get("value")
        return [] if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10_000_000 else ["value must be a non-negative int"]
    if t == "bool":
        return [] if isinstance(c.get("value"), bool) else ["value must be true/false"]
    if t == "event":
        if c.get("event_id") not in schema["events"]:
            return [f"unknown event_id {c.get('event_id')!r}"]
        v = c.get("values")
        if not isinstance(v, list) or not v or any(x not in f["statuses"] for x in v):
            return ["event statuses must be a non-empty subset of " + "/".join(f["statuses"])]
        return []
    return ["unsupported field type"]


def _cond_sql(c: dict, schema: dict) -> tuple[str, list]:
    f = schema["fields"][c["field"]]
    if f["type"] == "enum":
        vals = sorted(c["values"])
        ph = ", ".join("?" for _ in vals)
        return (f"{f['column']} IN ({ph})" if c["op"] == "in" else f"{f['column']} NOT IN ({ph})"), vals
    if f["type"] == "int":
        return f"{f['column']} {'>=' if c['op'] == 'gte' else '<='} ?", [c["value"]]
    if f["type"] == "bool":
        return f"{f['column']} = ?", [1 if c["value"] else 0]
    vals = sorted(c["values"])
    ph = ", ".join("?" for _ in vals)
    return ("EXISTS (SELECT 1 FROM event_attendance ea WHERE ea.contact_id = c.contact_id "
            f"AND ea.event_id = ? AND ea.status IN ({ph}))"), [c["event_id"], *vals]


def canonical(spec: dict) -> dict:
    """Order-independent form so equivalent specs hash and compile identically."""
    def norm(c):
        c = dict(c)
        if isinstance(c.get("values"), list):
            c["values"] = sorted(c["values"])
        return c
    key = lambda c: canonical_json(c)  # noqa: E731
    return {"version": SPEC_VERSION, "include": sorted((norm(c) for c in spec["include"]), key=key),
            "exclude": sorted((norm(c) for c in spec.get("exclude", [])), key=key)}


def compile_spec(spec: dict, schema: dict) -> tuple[str, list]:
    problems = validate_spec(spec, schema)
    if problems:
        raise SpecError("; ".join(problems))
    spec = canonical(spec)
    where, params = [], []
    for c in spec["include"]:
        s, p = _cond_sql(c, schema)
        where.append(s)
        params += p
    for c in spec["exclude"]:
        s, p = _cond_sql(c, schema)
        where.append(f"NOT COALESCE(({s}), FALSE)")
        params += p
    sql = ("SELECT c.contact_id\nFROM contacts c\nLEFT JOIN companies co ON co.company_id = c.company_id\nWHERE "
           + "\n  AND ".join(where) + "\nORDER BY c.contact_id")
    return sql, params


def spec_hash(spec: dict) -> str:
    return sha256_bytes(canonical_json(canonical(spec)).encode())


def run_segment(wh, spec: dict, schema: dict) -> tuple[list[str], str, list]:
    sql, params = compile_spec(spec, schema)
    return [r[0] for r in wh.query(sql, params)], sql, params
