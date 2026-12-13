"""Reviewed mapping memory for recurring exports, keyed by the export's header fingerprint.

Slice 2 holds every unrecognised value and every unknown header every time, so a weekly export from the same event platform
costs the same review effort each week. Here a named human can confirm decisions ONCE for a source, and the next file with
exactly the same header set reuses them, under deterministic rules:
  - exact fingerprint (sha256 of the sorted, normalised header set). One renamed or added header = no reuse, only a
    near-match proposal for a person (rig/proposer.py)
  - TTL (ttl_days, judged by the connector snapshot's source time); expired entries are not reused
  - schema binding: each remembered decision is bound to the SHA-256 of the property definition it was made against;
    if the connector snapshot shows that property changed, decisions for it are dropped (MEMORY_SCHEMA_CHANGED)
  - an 'ignore this column' decision is re-profiled with slice 2's dropped-column profiler; if the column now looks more
    sensitive (e.g. consent-like values appear), memory is refused for it (MEMORY_PROFILE_ESCALATED)
  - nothing is ever remembered for a consent or opt-out property, and a consent-shaped column cannot be silenced
  - header and value decisions are handed to slice 2 as vocabulary and registry-overlay entries, so slice 2's own value-fit
    checks still run on every file
  - deny entries ("in this source 'NA' does not mean North America") only tighten: they apply on exact AND near matches and
    never expire
The store is append-only JSONL with a hash chain. A broken chain disables memory entirely (MEMORY_STORE_INVALID) and the run
behaves like slice 2. New entries only arrive through approve_diff(): named human, full SHA-256 of the diff, diff TTL.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from ccp.approval import _is_agent
from ccp.audit import GENESIS
from ccp.mapping import fit
from ccp.schema import Snapshot
from ccp.untrusted import screen
from ccp.util import canonical_json, norm_key, parse_dt, read_json, sha256_bytes, sha256_file, write_json
from cig.dropped import profile
from cig.registry import alias_dict, norm_cell, resolve

from .schema_diff import prop_binding

FMT = "%Y-%m-%dT%H:%M:%SZ"
DECISION_FIELDS = ["kind", "subject", "key", "decision", "target", "suggested", "note"]


class MemoryError_(Exception):
    pass


def fingerprint(headers: list[str]) -> str:
    return sha256_bytes("\n".join(sorted(norm_key(h) for h in headers)).encode())


def _chain_hash(prev: str, rec: dict) -> str:
    return sha256_bytes((prev + canonical_json(rec)).encode())


def load_store(path: Path) -> tuple[list[dict], str]:
    """Return (entries, head_hash). Raises MemoryError_ if the chain is broken."""
    path = Path(path)
    if not path.exists():
        return [], GENESIS
    prev, out = GENESIS, []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise MemoryError_(f"line {n}: not JSON") from exc
        h = rec.pop("hash", None)
        if rec.get("prev_hash") != prev or _chain_hash(prev, rec) != h or rec.get("seq") != len(out) + 1:
            raise MemoryError_(f"line {n}: hash chain broken")
        out.append(rec["entry"])
        prev = h
    return out, prev


def _append(path: Path, entry: dict) -> str:
    entries, head = load_store(path)
    rec = {"seq": len(entries) + 1, "entry": entry, "prev_hash": head}
    rec["hash"] = _chain_hash(head, rec)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    return rec["hash"]


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def find(entries: list[dict], headers: list[str], mpol: dict) -> tuple[dict | None, dict | None]:
    """(exact entry, best near-match entry). The newest entry wins when several share a fingerprint."""
    fp = fingerprint(headers)
    exact = [e for e in entries if e["fingerprint"] == fp]
    if exact:
        return exact[-1], None
    cur = {norm_key(h) for h in headers}
    best, score = None, 0.0
    for e in entries:
        old = set(e["headers_norm"])
        j = _jaccard(cur, old)
        if j >= mpol["near_match_min_jaccard"] and max(len(cur - old), len(old - cur)) <= mpol["near_match_max_changed_headers"] and j > score:
            best, score = e, j
    return None, best


def _rank(mpol, code) -> int:
    return mpol["profile_rank"].get(code or "none", 3)


def reuse(entries: list[dict], headers: list[str], columns: list[list[str]], snap: Snapshot, now: datetime, mpol: dict,
          registry: dict, policy2: dict) -> dict:
    out = {"status": "none", "entry_id": None, "vocab": {}, "overlay": [], "deny": [], "findings": [], "dropped_props": [],
           "refused_columns": [], "near": None, "fingerprint": fingerprint(headers)}
    exact, near = find(entries, headers, mpol)
    consent = set(policy2["consent_type_properties"])
    if near is not None:
        out.update(status="near_match", near=near, deny=[tuple(d) for d in near.get("deny", [])])
        out["findings"].append({"code": "MEMORY_NEAR_MATCH", "severity": "medium", "row": None, "property": None,
                                "detail": f"header set is close to reviewed source '{near['source_label']}' ({near['id']}) but not identical; "
                                          "nothing reused except deny entries; see proposals3.json"})
        return out
    if exact is None:
        return out
    e = exact
    out["entry_id"] = e["id"]
    out["deny"] = [tuple(d) for d in e.get("deny", [])]
    if now > parse_dt(e["expires_at"]):
        out["status"] = "expired"
        out["findings"].append({"code": "MEMORY_EXPIRED", "severity": "low", "row": None, "property": None,
                                "detail": f"memory {e['id']} expired at {e['expires_at']}; full review this time (deny entries still apply)"})
        return out
    current = prop_binding(snap.props, e["binding"].keys())
    dropped = sorted(p for p, h in e["binding"].items() if current.get(p) != h)
    out["dropped_props"] = dropped
    for p in dropped:
        out["findings"].append({"code": "MEMORY_SCHEMA_CHANGED", "severity": "medium", "row": None, "property": p,
                                "detail": f"property '{p}' changed since memory {e['id']} was confirmed; its remembered decisions are not used"})
    idx = {norm_key(h): i for i, h in enumerate(headers)}
    partial = bool(dropped)
    for hk, dec in sorted(e["headers"].items()):
        if hk not in idx:
            continue
        col = columns[idx[hk]]
        raw = headers[idx[hk]]
        prop = dec.get("prop")
        if prop is None:
            now_code = (profile(raw, col, snap, registry, policy2) or {}).get("code")
            if now_code == "DROPPED_CONSENT_COLUMN" or _rank(mpol, now_code) > _rank(mpol, dec.get("profile_code")):
                partial = True
                out["refused_columns"].append(raw)
                out["findings"].append({"code": "MEMORY_PROFILE_ESCALATED", "severity": "high", "row": None, "property": None,
                                        "detail": f"column '{raw}' was confirmed as not imported when it looked like "
                                                  f"{dec.get('profile_code') or 'nothing notable'}; it now looks like {now_code}; memory not applied to it"})
                continue
            out["vocab"][hk] = {"key": raw, "prop": None, "source": f"memory:{e['id']}", "style": "memory",
                                "reason": f"confirmed not imported by {e['confirmed_by']} ({e['id']})"}
        else:
            if prop in consent or prop in dropped or prop not in snap.props:
                partial = True
                continue
            out["vocab"][hk] = {"key": raw, "prop": prop, "source": f"memory:{e['id']}", "style": "memory"}
    for v in e.get("values", []):
        if v["prop"] in consent or v["prop"] in dropped or v["option"] not in snap.option_values(v["prop"]):
            partial = True
            continue
        out["overlay"].append({"prop": v["prop"], "key": v["key"], "option": v["option"], "source": f"memory:{e['id']}"})
    out["status"] = "partial" if partial else "applied"
    return out


def deny_holds(deny: list, rows: list[list[str]], headers: list[str], mapping: list[dict]) -> list[dict]:
    """Rows whose cell for a denied (property, token) pair matches: held with MEMORY_DENY_TOKEN."""
    col_for = {d["target"]: d["index"] for d in mapping if d.get("status") == "mapped" and d.get("target")}
    out = []
    for prop, key in deny:
        i = col_for.get(prop)
        if i is None:
            continue
        for n, r in enumerate(rows, 1):
            if i < len(r) and norm_cell(r[i]) == norm_cell(key):
                out.append({"code": "MEMORY_DENY_TOKEN", "severity": "high", "row": n, "property": prop,
                            "detail": f"a reviewer recorded that '{key}' in this source does not mean a {prop} option; row held"})
    return out


def write_candidates(run_dir: Path, mapping: list[dict], queue: list[dict], proposals: dict) -> None:
    """memory_candidates.csv: what a reviewer could confirm. 'decision' is always blank; 'suggested' comes from proposals."""
    rows = []
    sug = {p["added"]: p for p in proposals.get("proposals", [])}
    for d in mapping:
        if d.get("method") == "quarantined":
            continue
        s = sug.get(d["header"])
        hint = f"same as '{s['removed']}' ({s['method']}, {s['confidence']})" if s else ""
        rows.append({"kind": "header", "subject": d["header"], "key": "", "decision": "", "target": d.get("target") or "",
                     "suggested": hint, "note": f"{d['status']} via {d.get('method')}"})
    for q in queue:
        rows.append({"kind": "value", "subject": q["property"], "key": q["key"], "decision": "", "target": "", "suggested": "",
                     "note": f"x{q['count']} {'eligible' if q['eligible'] == 'yes' else 'not eligible'}"})
    with open(Path(run_dir) / "memory_candidates.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=DECISION_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def build_diff(run_dir: Path, decisions_path: Path, now: datetime, mpol: dict, policy2: dict, registry: dict) -> dict:
    """Validate a human-edited decisions CSV against this run's evidence and write memory_diff.json. Fails closed per line."""
    run_dir = Path(run_dir)
    m3 = read_json(run_dir / "manifest3.json")
    snap = Snapshot.from_dict(read_json(run_dir / "snapshot.json"))
    mapping = read_json(Path(m3["slice2_run_dir"]) / "mapping.json")
    from ccp.util import decode_bytes, parse_csv_text
    text, _, _ = decode_bytes((run_dir / "input.csv").read_bytes())
    headers, rows = parse_csv_text(text)
    cols = [[r[i] if i < len(r) else "" for r in rows] for i in range(len(headers))]
    by_h = {d["header"]: d for d in mapping}
    queue_keys = set()
    qpath = Path(m3["slice2_run_dir"]) / "registry_queue.csv"
    with open(qpath, encoding="utf-8") as fh:
        for q in csv.DictReader(fh):
            queue_keys.add((q["property"], norm_cell(q["key"])))
    consent = set(policy2["consent_type_properties"])
    aliases = alias_dict(registry)
    entry_h, values, deny, rejected = {}, [], [], []
    with open(decisions_path, encoding="utf-8") as fh:
        lines = list(enumerate(csv.DictReader(fh), 2))
    # columns per property: what slice 2 mapped, plus what this diff proposes to map (validated in pass 2)
    cols_for: dict[str, list[int]] = {}
    for d in mapping:
        if d.get("status") == "mapped" and d.get("target"):
            cols_for.setdefault(d["target"], []).append(d["index"])
    for _, d in lines:
        if d.get("kind") == "header" and (d.get("decision") or "").strip().lower() == "map" and d.get("subject") in by_h:
            cols_for.setdefault((d.get("target") or "").strip(), []).append(by_h[d["subject"]]["index"])

    def observed(prop: str, key: str) -> bool:
        if (prop, norm_cell(key)) in queue_keys:
            return True
        return any(norm_cell(v) == norm_cell(key) for i in cols_for.get(prop, []) for v in cols[i])

    # pass 1: value decisions (so a header's value fit can count the aliases confirmed in the same diff)
    for i, d in lines:
        dec = (d.get("decision") or "").strip().lower()
        if d.get("kind") != "value" or dec in ("", "skip"):
            continue
        subj, key, target = d.get("subject", ""), d.get("key", ""), (d.get("target") or "").strip()
        why = None
        if screen(subj) or screen(key) or screen(target):
            why = "instruction-shaped text"
        elif subj in consent:
            why = "consent and opt-out properties are never remembered"
        elif dec == "deny":
            deny.append([subj, key])
        elif dec == "alias":
            if not observed(subj, key):
                why = "value was not observed in this run for that property"
            elif target not in snap.option_values(subj):
                why = "target is not an option of that property"
            elif resolve(snap, subj, key, registry)["status"] != "unknown":
                why = "value already resolves; nothing to remember"
            else:
                values.append({"prop": subj, "key": key, "option": target})
                aliases.setdefault(subj, {})[norm_cell(key)] = target
        else:
            why = f"unknown value decision '{dec}'"
        if why:
            rejected.append({"line": i, "kind": "value", "reason": why})
    # pass 2: header decisions
    for i, d in lines:
        dec = (d.get("decision") or "").strip().lower()
        kind = d.get("kind", "")
        if kind == "value" or dec in ("", "skip"):
            continue
        subj, target = d.get("subject", ""), (d.get("target") or "").strip()
        why = None
        if kind != "header":
            why = f"unknown kind '{kind}'"
        elif screen(subj) or screen(target):
            why = "instruction-shaped text"
        else:
            md = by_h.get(subj)
            if md is None:
                why = "header is not in this run"
            elif md.get("method") == "quarantined":
                why = "quarantined header"
            elif dec == "map":
                if target not in snap.props:
                    why = "unknown property"
                elif target in consent:
                    why = "consent and opt-out properties are never remembered"
                elif fit(snap, target, cols[md["index"]], aliases) < mpol["min_value_fit_for_map"]:
                    why = f"values do not fit {target}"
                else:
                    entry_h[norm_key(subj)] = {"raw": subj, "prop": target}
            elif dec == "ignore":
                code = (profile(subj, cols[md["index"]], snap, registry, policy2) or {}).get("code")
                if code not in mpol["ignore_allowed_profiles"]:
                    why = f"a column profiled as {code} cannot be silenced"
                else:
                    entry_h[norm_key(subj)] = {"raw": subj, "prop": None, "profile_code": code}
            else:
                why = f"unknown header decision '{dec}'"
        if why:
            rejected.append({"line": i, "kind": kind, "reason": why})
    bound = {v["prop"] for v in values} | {h["prop"] for h in entry_h.values() if h["prop"]}
    entry = {"fingerprint": fingerprint(headers), "headers_norm": sorted(norm_key(h) for h in headers), "headers": entry_h,
             "values": values, "deny": deny, "binding": prop_binding(snap.props, bound), "source_label": m3.get("source_label", ""),
             "from_run": m3["run_id"], "input_sha256": m3["input_sha256"], "snapshot_server_time": snap.exported_at}
    diff = {"entry": entry, "rejected": rejected, "created_at": now.strftime(FMT), "ttl_hours": mpol["diff_ttl_hours"],
            "decisions_sha256": sha256_file(decisions_path)}
    write_json(run_dir / "memory_diff.json", diff)
    return {"sha256": sha256_file(run_dir / "memory_diff.json"), "kept": len(entry_h) + len(values) + len(deny), "rejected": rejected}


def approve_diff(run_dir: Path, sha256: str, approver: str, now: datetime, approvers: dict, mpol: dict, store_path: Path,
                 snapshot_now: datetime) -> dict:
    run_dir = Path(run_dir)
    if _is_agent(approver, approvers.get("blocked_identities", [])):
        raise MemoryError_(f"'{approver}' is an agent, model or service identity and can never approve memory")
    who = approvers.get("approvers", {}).get(approver)
    if not who:
        raise MemoryError_(f"unknown approver '{approver}'")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise MemoryError_("memory approval needs the full 64-character SHA-256 of memory_diff.json")
    p = run_dir / "memory_diff.json"
    if not p.exists() or sha256_file(p) != sha256:
        raise MemoryError_("hash does not match memory_diff.json on disk; the diff changed after review")
    diff = read_json(p)
    if now - parse_dt(diff["created_at"]) > timedelta(hours=diff["ttl_hours"]):
        raise MemoryError_("memory diff expired; rebuild it")
    m3 = read_json(run_dir / "manifest3.json")
    if sha256_file(run_dir / "input.csv") != m3["input_sha256"]:
        raise MemoryError_("the run's input changed after planning")
    e = dict(diff["entry"])
    if not (e["headers"] or e["values"] or e["deny"]):
        raise MemoryError_("empty memory diff; nothing to approve")
    e["id"] = "mem-" + sha256[:10]
    e["confirmed_by"] = who["name"]
    e["approver_id"] = approver
    e["confirmed_at"] = snapshot_now.strftime(FMT)
    e["expires_at"] = (snapshot_now + timedelta(days=mpol["ttl_days"])).strftime(FMT)
    e["diff_sha256"] = sha256
    entries, _ = load_store(store_path)
    if any(x.get("diff_sha256") == sha256 for x in entries):
        return {"id": e["id"], "status": "already_stored"}
    head = _append(store_path, e)
    return {"id": e["id"], "status": "stored", "store_head": head}
