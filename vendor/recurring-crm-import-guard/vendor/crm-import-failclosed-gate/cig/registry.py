"""Fail-closed picklist registry with provenance, blank-cell semantics and a reviewed growth path.

resolve() accepts a raw cell only if, after trimming, whitespace collapsing and case folding, it equals an option value,
an option label, or a registry key. Everything else is 'unknown' and is HELD. There is no fuzzy matching. Cells that contain
invisible or control characters are 'invalid_chars' and also held. Consent-type properties have no registry keys at all:
load_registry() refuses a registry that contains one, and an approved overlay may not add one.
Every accepted key carries a source, so a reviewer can see whether it came from the dev pool, a cited document, my slice 1
alias table, or a named human.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from ccp.schema import Snapshot
from ccp.util import read_json

ROOT = Path(__file__).resolve().parent.parent
INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class RegistryError(Exception):
    pass


def norm_cell(raw: str) -> str:
    return " ".join((raw or "").split()).casefold()


def load_registry(root: Path = ROOT, overlay_path: Path | None = None) -> dict:
    reg = read_json(root / "config" / "picklist_registry.json")
    consent = set(reg.get("consent_properties", []))
    keys: dict[str, dict[str, dict]] = {}
    for prop, entries in reg["props"].items():
        if prop in consent and entries:
            raise RegistryError(f"consent property '{prop}' must not have registry keys (consent has no alias table)")
        for e in entries:
            keys.setdefault(prop, {})[norm_cell(e["key"])] = {"option": e["option"], "source": e["source"]}
    out = {"keys": keys, "consent": consent, "overlay": []}
    if overlay_path and Path(overlay_path).exists():
        ov = read_json(overlay_path)
        for e in ov.get("entries", []):
            if e["prop"] in consent:
                raise RegistryError("overlay may not add keys to a consent property")
            keys.setdefault(e["prop"], {})[norm_cell(e["key"])] = {"option": e["option"], "source": e["source"]}
            out["overlay"].append(e)
    return out


def alias_dict(registry: dict) -> dict:
    """The {prop: {key: option}} shape slice 1's validators expect, so both layers use the same keys."""
    return {p: {k: v["option"] for k, v in m.items()} for p, m in registry["keys"].items()}


def resolve(snapshot: Snapshot, prop: str, raw: str, registry: dict) -> dict:
    """Return {status, option, how, source}. status: ok | blank | unknown | ambiguous | invalid_chars."""
    if raw is None or not raw.strip():
        return {"status": "blank", "option": None, "how": "blank", "source": "blank_semantics"}
    if INVISIBLE.search(raw):
        return {"status": "invalid_chars", "option": None, "how": "invisible or control characters", "source": ""}
    if snapshot.props.get(prop, {}).get("field_type") == "checkbox" and ";" in raw:
        outs = [resolve(snapshot, prop, p, registry) for p in raw.split(";") if p.strip()]
        bad = next((o for o in outs if o["status"] != "ok"), None)
        if bad:
            return bad
        return {"status": "ok", "option": ";".join(dict.fromkeys(o["option"] for o in outs)), "how": "multi", "source": "option"}
    n = norm_cell(unicodedata.normalize("NFC", raw))
    opts = snapshot.options(prop)
    by_value = {o["value"] for o in opts if norm_cell(o["value"]) == n}
    by_label = {o["value"] for o in opts if norm_cell(o["label"]) == n}
    hits = by_value | by_label
    if len(hits) > 1:
        return {"status": "ambiguous", "option": None, "how": "label and value point to different options", "source": ""}
    if hits:
        return {"status": "ok", "option": next(iter(hits)), "how": "option_value" if by_value else "option_label", "source": "option"}
    if prop not in registry["consent"]:
        k = registry["keys"].get(prop, {}).get(n)
        if k and k["option"] in snapshot.option_values(prop):
            return {"status": "ok", "option": k["option"], "how": "registry", "source": k["source"]}
    return {"status": "unknown", "option": None, "how": "not an option, label or registry key", "source": ""}


def blank_rule(semantics: dict, prop: str) -> dict:
    return semantics["properties"].get(prop, semantics["default"])
