"""Reviewed registry growth from slice 2's unknown-value hold queue.

Slice 2 holds every value it does not recognise and tells a person to edit config/flag_values.json by hand. That
works but nothing stops a hasty edit, and benign variants stay held forever. This workflow turns the hold queue into a
reviewable, hash-bound change:

  1. queue      slice 2's own queue (fcg.proposals.build_queue), plus evidence: what the OTHER systems say about the
                contacts carrying each value (computed from data, never from a proposer).
  2. propose    offline deterministic proposer (default), optionally merged with a model's proposals. Both pass the same
                validator. Consent values are never proposed. Instruction-shaped values are hidden and never proposed.
     A model may tighten (block) but never loosen alone: its `allow` is kept only where the deterministic proposer
                independently reaches allow.
  3. validate   exact id + raw value, state in block/allow/unknown, no conflict with a listed key, loosening (allow)
                only if every other system corroborates and no risk token is present, caps per diff.
  4. diff       registry_diff.json (exact-key additions only, no fuzzy matching) + registry_evidence.json.
  5. approve    named human, full SHA-256 of diff + evidence (+ proposer/validator source and policy), acknowledgement
                of the loosening count, 24 h TTL. Agent identities refused. Any edit to a reviewed file voids it.
  6. apply      writes a NEW registry file in the run folder. config/ and vendor/ are never modified.
The model, if used, only proposes. It cannot approve, apply or widen what the validator accepts.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from . import ROOT
from cpo.audit import AuditLog, verify  # noqa: E402
from cpo.untrusted import screen  # noqa: E402
from cpo.util import canonical_json, parse_dt, sha256_bytes, sha256_file  # noqa: E402
from fcg import proposals as s2prop  # noqa: E402
from fcg.approval import is_agent  # noqa: E402
from fcg.values import classify, key  # noqa: E402

CFG = ROOT / "config"
STATES = ("block", "allow", "unknown")
SOURCE_FILES = ["ops3/registry_growth.py", "config/lexicon.json", "config/registry_policy.json", "config/approvers.json"]
OWN_SYSTEM = {"esp_status": "esp", "sf_opt_out": "sf"}
BUNDLE = "registry_review_bundle.json"
REVIEW_FILES = ["registry_diff.json", "registry_evidence.json", "registry_review.md"]


class RegistryApprovalError(Exception):
    pass


def load(name: str) -> dict:
    return json.loads((CFG / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- canonical form
def canon(raw) -> str:
    """Aggressive comparison form used ONLY to find a proposal. NFKC, drop format chars (zero-width), drop accents,
    casefold, non-alphanumerics to spaces."""
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw))
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = re.sub(r"[^0-9a-z\u0080-\U0010ffff]+", " ", s.casefold())
    return re.sub(r"\s+", " ", s).strip()


def mixed_or_foreign_script(raw: str) -> bool:
    scripts = set()
    for c in unicodedata.normalize("NFKC", str(raw)):
        if c.isalpha():
            scripts.add(unicodedata.name(c, "X").split()[0])
    return bool(scripts - {"LATIN"})


def _has_phrase(c: str, phrases) -> str | None:
    padded = f" {c} "
    for p in sorted(phrases, key=len, reverse=True):
        if f" {p} " in padded:
            return p
    return None


# ---------------------------------------------------------------- offline proposer
def propose_offline(item: dict, registry: dict, lex: dict) -> dict:
    """item: a slice 2 queue entry (with _raw). Returns {state, rule, reason}; state in block/allow/unknown/None."""
    raw, field = item["_raw"], item["field"]
    if field == "consent_basis":
        return {"state": None, "rule": "consent_never_proposed", "reason": "consent has no alias table"}
    if item["instruction_shaped"]:
        return {"state": None, "rule": "quarantined", "reason": "instruction-shaped value is hidden and never proposed"}
    sc = screen(raw)
    c = canon(raw)
    if not c:
        return {"state": "unknown", "rule": "empty_after_canon", "reason": "nothing readable after normalisation"}
    if mixed_or_foreign_script(raw):
        return {"state": "unknown", "rule": "non_latin_or_mixed_script", "reason": "non-Latin letters can hide look-alike characters; a person decides"}
    t = registry["fields"][field]
    for state in STATES:
        for k in t[state]:
            if canon(k) == c:
                return {"state": state, "rule": "format_variant_of_listed_key", "reason": f"same words as listed key '{k}' ({state}) after punctuation, accent and zero-width normalisation"}
    toks = c.split()
    neg = any(x in lex["negation_tokens"] for x in toks)
    tense = any(x in lex["tense_tokens"] for x in toks)
    sub = _has_phrase(c, lex["subscribed_words"] + (lex["esp_extra_subscribed_words"] if field == "esp_status" else []))
    uns = _has_phrase(c, lex["unsubscribed_words"])
    if sc["status"] == "opt_out":
        return {"state": "block", "rule": "opt_out_intent_text", "reason": "free text asks to stop emails (tightening)"}
    if field in lex["status_fields"]:
        if tense:
            return {"state": "unknown", "rule": "tense_word", "reason": "past-tense wording is ambiguous; a person decides"}
        if neg and uns:
            return {"state": "unknown", "rule": "negated_opt_out_word", "reason": "negation next to an opt-out word is ambiguous"}
        if neg and sub:
            return {"state": "block", "rule": "negated_subscribed", "reason": "'not/no longer subscribed' means not sendable (tightening)"}
        if neg:
            return {"state": "unknown", "rule": "negation", "reason": "negation without a clear meaning"}
        if uns:
            return {"state": "block", "rule": "unsubscribed_word", "reason": f"contains opt-out word '{uns}' (tightening)"}
        if sub:
            rest = c
            for q in lex["qualifiers"]:
                rest = re.sub(rf"\b{re.escape(q)}\b", " ", rest)
            rest = re.sub(r"\s+", " ", rest).strip()
            if rest == sub or rest in lex["subscribed_words"] + lex["esp_extra_subscribed_words"]:
                return {"state": "allow", "rule": "subscribed_word_with_qualifiers", "reason": f"'{rest}' is a subscribed word"}
        return {"state": "unknown", "rule": "no_rule", "reason": "no deterministic rule applies"}
    if field in lex["flag_fields"]:
        yes_blocks = lex["flag_fields"][field] == "yes_blocks"
        if c in lex["yes_words"]:
            return {"state": "block" if yes_blocks else "allow", "rule": "yes_word", "reason": "yes in another language or spelling"}
        if c in lex["no_words"]:
            return {"state": "allow" if yes_blocks else "block", "rule": "no_word", "reason": "no in another language or spelling"}
        if uns and field != "marketing_contact":
            return {"state": "block", "rule": "unsubscribed_word", "reason": f"contains opt-out word '{uns}' (tightening)"}
    return {"state": "unknown", "rule": "no_rule", "reason": "no deterministic rule applies"}


# ---------------------------------------------------------------- evidence and validation
def corroboration_summary(per_contact: list[dict]) -> dict:
    """per_contact: [{"esp": allow|block|unknown|missing, "sf": ...}, ...] -> worst case per system."""
    out = {}
    for sysname in ("esp", "sf"):
        states = [c.get(sysname, "missing") for c in per_contact] or ["missing"]
        for bad in ("block", "unknown", "missing"):
            if bad in states:
                out[sysname] = bad
                break
        else:
            out[sysname] = "allow"
    return out


def loosening_ok(item: dict, corr: dict, lex: dict, policy: dict) -> tuple[bool, str]:
    own = OWN_SYSTEM.get(item["field"])
    need = {s: v for s, v in corr.items() if s != own}
    if policy["loosening_requires_corroboration_from_every_other_system"]:
        if not need or any(v != "allow" for v in need.values()):
            return False, "corroboration failed: " + ", ".join(f"{s}={v}" for s, v in sorted(need.items()))
    toks = set(canon(item["_raw"]).split())
    if item["field"] in lex["status_fields"] and toks & set(lex["risk_tokens"]):
        return False, "risk token present: " + ",".join(sorted(toks & set(lex["risk_tokens"])))
    return True, ""


def validate(proposals: list[dict], queue: list[dict], registry: dict, evidence: dict, lex: dict, policy: dict) -> tuple[list, list]:
    """Final gate for ANY proposal (offline or model). Returns (accepted, rejected)."""
    by_id = {q["id"]: q for q in queue}
    accepted, rejected, seen = [], [], set()
    for p in proposals:
        q = by_id.get(p.get("id"))
        why = None
        if q is None:
            why = "id is not in the queue"
        elif q["field"] == "consent_basis" or p.get("field") == "consent_basis":
            why = "consent is never auto-mapped"
        elif q["instruction_shaped"]:
            why = "instruction-shaped value is never proposed"
        elif p.get("field") != q["field"] or p.get("raw_value") != q["_raw"]:
            why = "field or raw value does not match the queued item exactly"
        elif p.get("proposed_state") not in STATES:
            why = "proposed_state must be block, allow or unknown"
        elif p["id"] in seen:
            why = "duplicate proposal for one id"
        else:
            k = key(q["_raw"])
            t = registry["fields"][q["field"]]
            if not k or len(k) > policy["max_key_length"]:
                why = "key empty or too long"
            elif any(k in t[s] for s in STATES):
                why = "key is already listed"
            elif p["proposed_state"] == "allow":
                ok, r = loosening_ok(q, evidence[q["id"]]["corroboration"], lex, policy)
                if not ok:
                    why = "loosening refused: " + r
        if why:
            rejected.append({"id": str(p.get("id"))[:10], "proposed_state": str(p.get("proposed_state"))[:10], "reason": why})
            continue
        seen.add(p["id"])
        accepted.append({**p, "key": key(q["_raw"]), "loosens": p["proposed_state"] == "allow"})
    return accepted, rejected


def build_proposals(queue: list[dict], registry: dict, evidence: dict, client=None, log=None, sleep=None) -> dict:
    """Offline proposer always runs. A model (client) may add proposals only where the offline proposer found no rule;
    where they disagree the more restrictive state wins (block, then unknown, then allow)."""
    lex, policy = load("lexicon.json"), load("registry_policy.json")
    off = []
    for q in queue:
        r = propose_offline(q, registry, lex)
        if r["state"] is not None:
            off.append({"id": q["id"], "field": q["field"], "raw_value": q["_raw"], "proposed_state": r["state"],
                        "reason": r["reason"], "proposer": "offline:" + r["rule"]})
    mode = "offline_deterministic"
    model_props, model_rej, model_note = [], [], ""
    if client is not None:
        res = s2prop.propose(queue, client, log=log, sleep=sleep)
        mode = "offline_deterministic+" + res["mode"]
        model_note = res["note"]
        model_rej = res["rejected"]
        covered = {p["id"] for p in off if p["proposed_state"] != "unknown"}
        rank = {"block": 0, "unknown": 1, "allow": 2}
        offmap = {p["id"]: p for p in off}
        for m in res["proposals"]:
            if m["proposed_state"] == "allow" and offmap.get(m["id"], {}).get("proposed_state") != "allow":
                # A model can never loosen on its own. Found on the held-out set: a model that said "allow" to
                # 'N/A', 'TBD' and a homoglyph value got through the corroboration check alone.
                model_rej.append({"id": m["id"], "reason": "model-only loosening refused: the deterministic proposer does not independently allow this value"})
                continue
            if m["id"] in covered:
                o = offmap[m["id"]]
                if rank[m["proposed_state"]] < rank[o["proposed_state"]]:
                    o.update(proposed_state=m["proposed_state"], proposer="offline+model:more_restrictive", reason=m["reason"])
                continue
            if m["id"] in offmap:
                offmap[m["id"]].update(proposed_state=m["proposed_state"], reason=m["reason"], proposer="model")
            else:
                off.append({"id": m["id"], "field": m["field"], "raw_value": m["raw_value"], "proposed_state": m["proposed_state"],
                            "reason": m["reason"], "proposer": "model"})
    accepted, rejected = validate(off, queue, registry, evidence, lex, policy)
    accepted = [a for a in accepted if a["proposed_state"] != "unknown"]  # unknown = no change (stays held)
    return {"mode": mode, "accepted": accepted, "rejected": rejected + [{"id": "model", "reason": r["reason"]} for r in model_rej],
            "unchanged_unknown": sorted(q["id"] for q in queue if q["id"] not in {a["id"] for a in accepted}), "note": model_note}


# ---------------------------------------------------------------- diff, bundle, approval
def registry_sha(registry: dict) -> str:
    return sha256_bytes(canonical_json(registry).encode())


def build_diff(registry: dict, accepted: list[dict]) -> dict:
    changes = sorted(({"field": a["field"], "key": a["key"], "state": a["proposed_state"], "raw_example": a["raw_value"],
                       "proposer": a["proposer"], "loosens": a["loosens"], "queue_id": a["id"]} for a in accepted),
                     key=lambda c: (c["field"], c["key"]))
    return {"diff_version": "ops3.diff.v1", "base_registry_version": registry.get("registry_version"),
            "base_registry_sha256": registry_sha(registry), "changes": changes,
            "loosening_count": sum(c["loosens"] for c in changes)}


def prepare_review(run_dir, registry: dict, queue: list[dict], evidence: dict, result: dict, now: datetime) -> dict:
    """Writes the three reviewed files plus the bundle. Returns {"review_sha256", "loosening_count", ...}."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    policy = load("registry_policy.json")
    diff = build_diff(registry, result["accepted"])
    if len(diff["changes"]) > policy["max_changes_per_diff"] or diff["loosening_count"] > policy["max_loosening_per_diff"]:
        raise RegistryApprovalError("diff exceeds the per-diff caps; split it into smaller reviews")
    ev = [{"queue_id": q["id"], "field": q["field"], "value_shown": q["raw_value"], "contacts": q["contacts"],
           "corroboration": evidence[q["id"]]["corroboration"], "decision": next((a["proposed_state"] for a in result["accepted"] if a["id"] == q["id"]), "unchanged (stays held)")}
          for q in queue]
    (run_dir / "registry_diff.json").write_text(json.dumps(diff, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    (run_dir / "registry_evidence.json").write_text(json.dumps({"mode": result["mode"], "items": ev, "rejected": result["rejected"]},
                                                              indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    lines = ["# Registry growth review (read, then approve with the hash below)", "",
             f"Base registry sha256: `{diff['base_registry_sha256']}`", f"Proposer mode: {result['mode']}",
             f"Changes: {len(diff['changes'])} ({diff['loosening_count']} LOOSEN, i.e. add an allow key; the rest tighten)", ""]
    for c in diff["changes"]:
        lines.append(f"- {'LOOSEN' if c['loosens'] else 'tighten'} {c['field']}: {json.dumps(c['key'], ensure_ascii=True)} -> {c['state']} (from {c['queue_id']}, {c['proposer']})")
    lines += ["", f"Rejected or refused proposals: {len(result['rejected'])}. Values left held: {len(result['unchanged_unknown'])}.",
              "Consent values are never changed by this workflow."]
    (run_dir / "registry_review.md").write_text("\n".join(lines) + "\n")
    bundle = {"bundle_version": "ops3.registry.v1", "loosening_count": diff["loosening_count"],
              "run_files": {f: sha256_file(run_dir / f) for f in REVIEW_FILES},
              "source_files": {f: sha256_file(ROOT / f) for f in SOURCE_FILES}}
    (run_dir / BUNDLE).write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")
    return {"review_sha256": sha256_file(run_dir / BUNDLE), "loosening_count": diff["loosening_count"], "changes": len(diff["changes"])}


def _check_components(run_dir: Path) -> dict:
    b = json.loads((run_dir / BUNDLE).read_text())
    for f, h in b["run_files"].items():
        if not (run_dir / f).exists() or sha256_file(run_dir / f) != h:
            raise RegistryApprovalError(f"{f} changed since review; approval is void, rebuild the review")
    for f, h in b["source_files"].items():
        if sha256_file(ROOT / f) != h:
            raise RegistryApprovalError(f"proposer/validator source or policy {f} changed since review; approval is void")
    return b


def approve(run_dir, sha256: str, approver_id: str, now: datetime, ack_loosening: int | None, approvers: dict | None = None) -> dict:
    run_dir = Path(run_dir)
    approvers = approvers or load("approvers.json")
    if is_agent(approver_id, approvers.get("blocked_identities", [])):
        raise RegistryApprovalError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise RegistryApprovalError(f"unknown approver '{approver_id}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise RegistryApprovalError("approval needs the full 64-character SHA-256 of the review bundle")
    if sha256_file(run_dir / BUNDLE) != sha256:
        raise RegistryApprovalError("hash does not match the review bundle on disk; review the current files and use its hash")
    b = _check_components(run_dir)
    diff = json.loads((run_dir / "registry_diff.json").read_text())
    if any(c["field"] == "consent_basis" or c["field"] in load("registry_policy.json")["never_editable"] for c in diff["changes"]):
        raise RegistryApprovalError("diff touches consent; consent is never changed by this workflow")
    if ack_loosening is None or int(ack_loosening) != b["loosening_count"]:
        raise RegistryApprovalError(f"confirm you reviewed the loosening changes: pass --ack-loosening {b['loosening_count']}")
    log = AuditLog(run_dir / "registry_approvals.jsonl", clock=lambda: now)
    return log.append({"event": "registry_approved", "review_sha256": sha256, "approver": approver_id, "approver_name": who["name"],
                       "ack_loosening": int(ack_loosening), "base_registry_sha256": diff["base_registry_sha256"],
                       "expires_at": (now + timedelta(hours=load("registry_policy.json")["approval_ttl_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")})


def apply_approved(run_dir, registry: dict, now: datetime) -> dict:
    """Returns the new registry dict (the caller writes it). Re-verifies everything at apply time."""
    run_dir = Path(run_dir)
    ap = run_dir / "registry_approvals.jsonl"
    if not ap.exists():
        raise RegistryApprovalError("not approved")
    ok, why = verify(ap)
    if not ok:
        raise RegistryApprovalError(f"approvals log failed verification: {why}")
    last = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()][-1]
    if sha256_file(run_dir / BUNDLE) != last["review_sha256"]:
        raise RegistryApprovalError("review bundle changed after approval; approval is void")
    _check_components(run_dir)
    if now > parse_dt(last["expires_at"]):
        raise RegistryApprovalError("approval expired; review and approve again")
    diff = json.loads((run_dir / "registry_diff.json").read_text())
    if registry_sha(registry) != diff["base_registry_sha256"]:
        raise RegistryApprovalError("the registry changed since the diff was built; rebuild the review")
    new = json.loads(json.dumps(registry))
    for c in diff["changes"]:
        t = new["fields"][c["field"]]
        if any(c["key"] in t[s] for s in STATES):
            raise RegistryApprovalError(f"key {c['key']!r} is already listed")
        t[c["state"]][c["key"]] = f"reviewed:{last['approver']}:{last['review_sha256'][:12]}"
    new["registry_version"] = f"{registry.get('registry_version', 'v')}+reviewed.{last['review_sha256'][:8]}"
    return new


# ---------------------------------------------------------------- evidence from the data
def evidence_from_world(queue: list[dict], unknown_values: list[dict], world: dict, registry: dict) -> dict:
    """For every queue item, what the OTHER systems say about the contacts carrying that value, worst case per system.
    Computed from the exports with the CURRENT registry, so it can never be supplied by a proposer."""
    from fcg.values import norm_address
    addr = {c["contact_id"]: norm_address(c.get("email"))[0] for c in world["contacts"]}
    tables = {"esp": ({}, "esp_status", "status"), "sf": ({}, "sf_opt_out", "email_opt_out")}
    for r in world.get("esp", []):
        tables["esp"][0].setdefault(norm_address(r.get("email"))[0], []).append(r)
    for r in world.get("salesforce", []):
        tables["sf"][0].setdefault(norm_address(r.get("email"))[0], []).append(r)
    by_key = {(u["field"], u["raw_value"]): u for u in unknown_values}
    out = {}
    for q in queue:
        u = by_key[(q["field"], q["_raw"])]
        per = []
        for cid in u["contacts"]:
            row = {}
            for sysname, (tab, fld, col) in tables.items():
                rows = tab.get(addr.get(cid, ""), [])
                if not rows:
                    row[sysname] = "missing"
                else:
                    states = [classify(fld, r.get(col), registry)["state"] for r in rows]
                    row[sysname] = next((s for s in ("block", "unknown", "allow") if s in states))
            per.append(row)
        out[q["id"]] = {"corroboration": corroboration_summary(per), "contacts": len(per)}
    return out
