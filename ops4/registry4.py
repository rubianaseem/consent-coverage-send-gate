"""Slice 4 value proposals: symbol-aware and source-cited, still exact keys, still reviewed by a named human.

Slice 3's offline proposer kept symbols in its canonical form, so 'Subscribed' plus a check mark found no rule (a
recall miss recorded in slice 3's evaluation). Slice 4 adds three things in front of slice 3's proposer and changes
nothing after it:
  1. symbols   ticks / ballot crosses / empty boxes read with the column's own polarity (config/symbols.json).
               In a status column a lone symbol stays unknown; a symbol next to words defers to the words, and a
               symbol that contradicts the words makes the value unknown.
  2. sourced   documented vendor enumerations (config/sourced_values.json), exact key only, each with its URL.
  3. merge     a model, if configured, may tighten but can never loosen on its own: its allow survives only where
               this deterministic proposer independently reaches allow (rule kept from slice 3).
Every proposal then goes through slice 3's validator unchanged (exact raw value, corroboration from every other system
for any allow, risk tokens, caps, consent refused) and slice 3's hash-bound review, approve and apply functions.
This module never edits a registry file: apply returns a new dict, and only after a named human approved the bundle.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from . import ROOT
from cpo.untrusted import screen  # noqa: E402
from cpo.util import sha256_bytes, sha256_file  # noqa: E402
from fcg import proposals as s2prop  # noqa: E402
from fcg.values import key  # noqa: E402
from ops3 import registry_growth as rg  # noqa: E402

CFG = ROOT / "config"
SOURCES4 = ["ops4/registry4.py", "config/symbols.json", "config/sourced_values.json"]


def _load(name):
    return json.loads((CFG / name).read_text(encoding="utf-8"))


def sources_sha() -> dict:
    return {f: sha256_file(ROOT / f) for f in SOURCES4}


def split_symbols(raw: str, sym: dict) -> tuple[str | None, str, bool]:
    """Returns (symbol_class or None, remaining text, conflicting_symbols). Zero-width and format chars are dropped first."""
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw))
    s = "".join(c for c in s if unicodedata.category(c) != "Cf").strip()
    found = set()
    rest = s
    for cls in ("tick", "no", "ambiguous"):
        for t in sorted(sym[cls], key=len, reverse=True):
            if len(t) == 1 and t.isalpha():
                # a plain letter counts only when it stands alone (the whole value)
                if rest.strip().casefold() == t:
                    found.add(cls)
                    rest = ""
                continue
            if t.casefold() in rest.casefold():
                found.add(cls)
                rest = re.sub(re.escape(t), " ", rest, flags=re.I)
    rest = re.sub(r"\s+", " ", rest).strip()
    if not found:
        return None, s, False
    return (found.pop() if len(found) == 1 else "conflict"), rest, len(found) > 1


def _flag_state(field: str, yes: bool, lex: dict) -> str:
    yes_blocks = lex["flag_fields"][field] == "yes_blocks"
    return ("block" if yes_blocks else "allow") if yes else ("allow" if yes_blocks else "block")


def propose_offline4(item: dict, registry: dict, lex: dict, sym: dict, sourced: dict) -> dict:
    """item: a slice 2 queue entry (with _raw). Returns {state, rule, reason}; state None means 'never proposed'."""
    raw, field = item["_raw"], item["field"]
    if field == "consent_basis":
        return {"state": None, "rule": "consent_never_proposed", "reason": "consent has no alias table"}
    if item["instruction_shaped"] or screen(raw)["status"] == "quarantined":
        return {"state": None, "rule": "quarantined", "reason": "instruction-shaped value is hidden and never proposed"}
    k = key(raw)
    src = sourced["fields"].get(field, {}).get(k)
    if src:
        return {"state": src["state"], "rule": "sourced_enum", "reason": f"documented value: {src['meaning']} ({src['source']})"}
    c = rg.canon(raw)
    for p in sourced["field_value_patterns"]:
        if p["field"] == field and c == p["canon"]:
            return {"state": p["state"], "rule": "sourced_field_value", "reason": f"documented field value: {p['meaning']} ({p['source']})"}
    cls, rest, _ = split_symbols(raw, sym)
    if cls is None:
        r = rg.propose_offline(item, registry, lex)
        return {**r, "rule": "s3:" + r["rule"]}
    if cls == "conflict":
        return {"state": "unknown", "rule": "symbol_conflict", "reason": "the value carries symbols with opposite meanings"}
    if rest:
        r = rg.propose_offline({**item, "_raw": rest}, registry, lex) if not rg.mixed_or_foreign_script(rest) else \
            {"state": "unknown", "rule": "non_latin_or_mixed_script", "reason": "non-Latin letters next to a symbol"}
        words = r["state"]
    else:
        words = None
    if field in lex["flag_fields"]:
        if cls == "ambiguous":
            if words == "block":
                return {"state": "block", "rule": "symbol_ambiguous_words_block", "reason": "the words alone block (tightening)"}
            return {"state": "unknown", "rule": "symbol_ambiguous", "reason": "a multiplication-style cross can mean no or checked; a person decides"}
        s = _flag_state(field, cls == "tick", lex)
        if words is None:
            return {"state": s, "rule": f"symbol_{cls}", "reason": f"{'tick = yes' if cls == 'tick' else 'cross/empty box = no'} in a {lex['flag_fields'][field]} column"}
        if words == s:
            return {"state": s, "rule": f"symbol_{cls}_and_words_agree", "reason": "symbol and words agree"}
        if words == "block" or s == "block":
            if words == "unknown" and s == "block":
                return {"state": "block", "rule": f"symbol_{cls}_blocks", "reason": "the symbol alone blocks and the words do not contradict it (tightening)"}
        return {"state": "unknown", "rule": "symbol_words_disagree", "reason": "symbol and words disagree or the words are unclear"}
    # status columns: the symbol adds nothing on its own
    if words is None:
        return {"state": "unknown", "rule": "lone_symbol_in_status_column", "reason": "a lone symbol in a status column has no agreed meaning"}
    if cls == "tick":
        return {"state": words, "rule": "tick_defers_to_words", "reason": f"tick ignored; words say {words}"}
    if cls == "no" and words == "block":
        return {"state": "block", "rule": "cross_and_block_words", "reason": "cross next to opt-out words (tightening)"}
    if cls == "ambiguous" and words == "block":
        return {"state": "block", "rule": "symbol_ambiguous_words_block", "reason": "the words alone block (tightening)"}
    return {"state": "unknown", "rule": "symbol_words_disagree", "reason": "a cross or ambiguous symbol next to non-blocking words"}


def build_proposals4(queue: list[dict], registry: dict, evidence: dict, client=None, log=None, sleep=None) -> dict:
    """Same output shape as slice 3's rg.build_proposals, so slice 3's prepare_review / approve / apply work unchanged."""
    lex, policy, sym, sourced = rg.load("lexicon.json"), rg.load("registry_policy.json"), _load("symbols.json"), _load("sourced_values.json")
    off = []
    for q in queue:
        r = propose_offline4(q, registry, lex, sym, sourced)
        if r["state"] is not None:
            off.append({"id": q["id"], "field": q["field"], "raw_value": q["_raw"], "proposed_state": r["state"],
                        "reason": r["reason"][:200], "proposer": "offline4:" + r["rule"]})
    src_sha = sha256_bytes(json.dumps(sources_sha(), sort_keys=True).encode())
    mode = f"offline4_deterministic(sources_sha256={src_sha})"
    model_rej, note = [], ""
    if client is not None:
        res = s2prop.propose(queue, client, log=log, sleep=sleep)
        mode += "+" + res["mode"]
        note = res["note"]
        model_rej = list(res["rejected"])
        rank = {"block": 0, "unknown": 1, "allow": 2}
        offmap = {p["id"]: p for p in off}
        for m in res["proposals"]:
            o = offmap.get(m["id"])
            if m["proposed_state"] == "allow" and (o is None or o["proposed_state"] != "allow"):
                model_rej.append({"id": m["id"], "reason": "model-only loosening refused: the deterministic proposer does not independently allow this value"})
                continue
            if o is None:
                off.append({"id": m["id"], "field": m["field"], "raw_value": m["raw_value"], "proposed_state": m["proposed_state"],
                            "reason": m["reason"], "proposer": "model"})
                offmap[m["id"]] = off[-1]
            elif rank[m["proposed_state"]] < rank[o["proposed_state"]]:
                o.update(proposed_state=m["proposed_state"], proposer=o["proposer"] + "+model:more_restrictive", reason=m["reason"])
    accepted, rejected = rg.validate(off, queue, registry, evidence, lex, policy)
    accepted = [a for a in accepted if a["proposed_state"] != "unknown"]
    return {"mode": mode, "accepted": accepted, "rejected": rejected + [{"id": str(r.get("id", "model"))[:10], "reason": r["reason"]} for r in model_rej],
            "unchanged_unknown": sorted(q["id"] for q in queue if q["id"] not in {a["id"] for a in accepted}), "note": note,
            "offline_states": {p["id"]: p["proposed_state"] for p in off}}


def prepare_review4(run_dir, registry, queue, evidence, result, now):
    """slice 3's review files + ops4_sources.json (hashes of this proposer and its config). The proposer hash is inside
    the evidence file's mode string, so it is covered by the bundle hash the human approves."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "ops4_sources.json").write_text(json.dumps(sources_sha(), indent=1, sort_keys=True) + "\n")
    return rg.prepare_review(run_dir, registry, queue, evidence, result, now)


def approve4(run_dir, sha256: str, approver_id: str, now, ack_loosening):
    return rg.approve(run_dir, sha256, approver_id, now, ack_loosening, approvers=_load("approvers.json"))


def apply4(run_dir, registry: dict, now) -> dict:
    run_dir = Path(run_dir)
    recorded = json.loads((run_dir / "ops4_sources.json").read_text())
    if recorded != sources_sha():
        raise rg.RegistryApprovalError("slice 4 proposer or its config changed since review; approval is void")
    ev = json.loads((run_dir / "registry_evidence.json").read_text())
    if sha256_bytes(json.dumps(recorded, sort_keys=True).encode()) not in ev["mode"]:
        raise rg.RegistryApprovalError("ops4_sources.json does not match the reviewed evidence; approval is void")
    return rg.apply_approved(run_dir, registry, now)
