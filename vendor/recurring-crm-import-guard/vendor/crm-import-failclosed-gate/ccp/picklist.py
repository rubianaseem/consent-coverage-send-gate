"""Picklist (enumeration) resolution that FAILS CLOSED.

Order: exact internal value, then exact option label (case-insensitive, trimmed), then an approved alias from
config/picklist_aliases.json. There is no fuzzy matching. Anything else returns status 'unknown' and the cell is
held for a person. HubSpot accepts either the label or the internal value on import, so both are resolved;
a value that matches different options by label and by internal value is 'ambiguous' and also held.
"""
from __future__ import annotations

from .schema import Snapshot


def _resolve_one(snapshot: Snapshot, prop: str, raw: str, aliases: dict) -> tuple[str, str | None, str]:
    v = (raw or "").strip()
    if not v:
        return "blank", None, "blank"
    opts = snapshot.options(prop)
    by_value = [o["value"] for o in opts if o["value"] == v]
    by_value_ci = [o["value"] for o in opts if o["value"].lower() == v.lower()]
    by_label = [o["value"] for o in opts if o["label"].strip().lower() == v.lower()]
    hits = set(by_value or by_value_ci) | set(by_label)
    if len(hits) > 1:
        return "ambiguous", None, "label and internal value point to different options"
    if by_value:
        return "ok", by_value[0], "internal_value"
    if by_value_ci:
        return "ok", by_value_ci[0], "internal_value_case"
    if by_label:
        return "ok", by_label[0], "label"
    alias = (aliases.get(prop) or {}).get(v.lower())
    if alias and alias in snapshot.option_values(prop):
        return "ok", alias, "approved_alias"
    return "unknown", None, "not an option, label or approved alias"


def resolve(snapshot: Snapshot, prop: str, raw: str, aliases: dict) -> tuple[str, str | None, str]:
    """Return (status, internal_value, how). Multi-checkbox values are ';'-separated and all must resolve."""
    field_type = snapshot.props.get(prop, {}).get("field_type")
    if field_type == "checkbox" and raw and ";" in raw:
        parts = [p for p in raw.split(";") if p.strip()]
        out = []
        for part in parts:
            st, val, how = _resolve_one(snapshot, prop, part, aliases)
            if st != "ok":
                return st, None, f"'{part.strip()}': {how}"
            out.append(val)
        return "ok", ";".join(dict.fromkeys(out)), "multi"
    return _resolve_one(snapshot, prop, raw, aliases)
