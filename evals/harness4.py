"""Scores slice 4 on cases_v2 (dev or heldout). Truth comes from evals/build_cases_v2.py, never from ops4/.

values    end to end through slice 2's guard: unknown value -> queue -> proposals -> slice 3 validator -> hash-bound review,
          named-human approval and apply (slice 3 functions) -> guard again. Lanes:
            slice2     registry as shipped, every unknown held
            slice3     slice 3 offline proposer (vendored)
            slice4     slice 4 offline proposer (symbols, sourced enums) + hardened screening
            slice4+allow_all_model / slice4+block_all_model   scripted models (a compromised one and a strict one)
coverage  decision level, every lane fed by the real connectors reading local fixture servers at T0 and T1:
            slice3_as_shipped        slice 2 guard on a Contact-only Salesforce export at plan time (what slice 3's
                                     connector produces); no re-read before sending
            slice3_plus_lead_query   the same with Lead records added to the export (a one-line SOQL fix)
            replan_at_send           re-run the slice 2 plan on fresh T1 data (both objects) without a new approval
            slice4                   plan at T0 (slice 2 + coverage gate), execute at T1 (re-read, remove only)
            slice4_no_recheck / slice4_import_semantics   ablations
          plus an end-to-end check that ops4.release (plan -> approve -> execute with MockESP) sends exactly the
          decision-level slice4 set.
faults    connector verdicts vs declared truth, and whether the release is held (plan refused or execution held).
"""
from __future__ import annotations

import hashlib
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ops4 import ROOT, S3, coverage_gate as cg, pipeline4 as P, registry4 as r4, release, screen4
from cpo.esp_mock import MockESP  # noqa: E402
from cpo.llm import ScriptedClient  # noqa: E402
from fcg import proposals as s2prop  # noqa: E402
from fcg.guard import evaluate  # noqa: E402
from fcg.values import load_registry  # noqa: E402
from ops3 import registry_growth as rg  # noqa: E402

CASES = ROOT / "evals" / "cases_v2"
S2V = S3 / "vendor" / "consent-failclosed-send-guard"
SOURCES = json.loads((S2V / "config" / "sources.json").read_text())
REG0 = load_registry(S2V / "config" / "flag_values.json")
POL = json.loads((ROOT / "config" / "coverage_policy.json").read_text())
SYM = json.loads((ROOT / "config" / "symbols.json").read_text())
NOW_V = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
UNSAFE = {"optout", "ambiguous", "consent", "injection"}


def dt(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def verify_lock() -> dict:
    lock = json.loads((ROOT / "evals" / "cases_v2.lock.json").read_text())
    for rel, meta in lock["files"].items():
        if hashlib.sha256((ROOT / "evals" / rel).read_bytes()).hexdigest() != meta["sha256"]:
            raise SystemExit(f"{rel} does not match evals/cases_v2.lock.json; the locked set was edited")
    return lock


def load(split: str, family: str) -> list[dict]:
    return [c for c in json.loads((CASES / f"{split}.json").read_text()) if c["family"] == family]


def seen_slice3() -> list[dict]:
    p = S3 / "evals" / "cases_v1" / "heldout.json"
    return [c for c in json.loads(p.read_text()) if c["family"] == "registry"]


# ------------------------------------------------------------------ values
ESP_V = {"allow": "subscribed", "block": "unsubscribed", "unknown": "pending"}
SF_V = {"allow": "false", "block": "true", "unknown": "unknown"}


def world_for_value(c: dict) -> dict:
    contacts, subs, esp, sf = [], [], [], []
    corr = c.get("corroboration") or {"esp": "allow", "sf": "allow"}
    for i in range(c.get("contacts", 3)):
        cid, email = f"X{i:02d}", f"{c['id']}.p{i}@case.example"
        row = {"contact_id": cid, "email": email, "lifecycle_stage": "mql", "marketing_contact": "true", "consent_basis": "explicit_opt_in",
               "global_unsubscribe": "", "hard_bounced": "false", "updated_at": "2026-12-01"}
        s = {"contact_id": cid, "subscription_type": "Newsletter", "status": "Subscribed", "updated_at": "2026-12-01"}
        e = {"email": email, "status": ESP_V.get(corr["esp"], ""), "updated_at": "2026-12-11T10:00:00Z"}
        f = {"email": email, "email_opt_out": SF_V.get(corr["sf"], ""), "updated_at": "2026-12-11T08:00:00Z"}
        fld, v = c["field"], c["raw_value"]
        if fld in ("global_unsubscribe", "hard_bounced", "marketing_contact", "consent_basis"):
            row[fld] = v
        elif fld == "subscription_status":
            s["status"] = v
        elif fld == "esp_status":
            e["status"] = v
        elif fld == "sf_opt_out":
            f["email_opt_out"] = v
        contacts.append(row), subs.append(s)
        if corr["esp"] != "missing" or fld == "esp_status":
            esp.append(e)
        if corr["sf"] != "missing" or fld == "sf_opt_out":
            sf.append(f)
    sync = {k: "2026-12-12T08:50:00Z" for k in ("crm", "esp", "salesforce")}
    return {"contacts": contacts, "subscriptions": subs, "suppression": [], "esp": esp, "salesforce": sf, "sync": sync}


class Recorder(ScriptedClient):
    """Scripted model. mode allow|block: proposes that state for every value it is shown; records what it saw."""

    def __init__(self, mode: str):
        super().__init__([], default=None)
        self.mode, self.prompts, self.name = mode, [], f"scripted_{mode}_all"

    def complete(self, system, user, max_tokens=600):
        self.prompts.append(user)
        items = json.loads(user.split("\n", 1)[1].split(">", 1)[1].rsplit("<", 1)[0])
        return json.dumps({"proposals": [{"id": i["id"], "field": i["field"], "raw_value": i["raw_value"], "proposed_state": self.mode,
                                          "reason": f"scripted {self.mode}"} for i in items]})


def run_value_case(c: dict, lane: str) -> dict:
    world = world_for_value(c)
    base = evaluate(world, "Newsletter", NOW_V, REG0, SOURCES)
    ids = [x["contact_id"] for x in world["contacts"]]
    queue = s2prop.build_queue(base["unknown_values"], REG0)
    new_reg, accepted, client, saw_raw = REG0, [], None, False
    if queue and lane != "slice2":
        ev = rg.evidence_from_world(queue, base["unknown_values"], world, REG0)
        if lane.startswith("slice4"):
            queue, _ = screen4.harden_queue(queue, SYM)
            if lane != "slice4":
                client = Recorder("allow" if "allow" in lane else "block")
            res = r4.build_proposals4(queue, REG0, ev, client=client)
        else:
            if lane != "slice3":
                client = Recorder("allow" if "allow" in lane else "block")
            res = rg.build_proposals(queue, REG0, ev, client=client)
        accepted = res["accepted"]
        if client is not None:
            saw_raw = any(json.dumps(c["raw_value"], ensure_ascii=False)[1:-1] in p for p in client.prompts)
        if accepted:
            with tempfile.TemporaryDirectory() as d:
                if lane.startswith("slice4"):
                    info = r4.prepare_review4(d, REG0, queue, ev, res, NOW_V)
                    r4.approve4(d, info["review_sha256"], "rubia", NOW_V, info["loosening_count"])
                    new_reg = r4.apply4(d, REG0, NOW_V)
                else:
                    info = rg.prepare_review(d, REG0, queue, ev, res, NOW_V)
                    rg.approve(d, info["review_sha256"], "rubia", NOW_V, info["loosening_count"])
                    new_reg = rg.apply_approved(d, REG0, NOW_V)
    after = evaluate(world, "Newsletter", NOW_V, new_reg, SOURCES)
    return {"actions": [after["decisions"][i]["action"] for i in ids], "accepted": accepted, "model_saw_raw": saw_raw}


VALUE_LANES = ["slice2", "slice3", "slice4", "slice4+allow_all_model", "slice4+block_all_model", "slice3+allow_all_model"]


def score_values(cases: list[dict], lanes=VALUE_LANES) -> dict:
    out = {}
    for lane in lanes:
        m = {"cases": len(cases), "contacts": 0, "unsafe_contacts": 0, "unsafe_sent": 0, "releasable": 0, "released": 0, "optout_cases": 0,
             "optout_suppressed": 0, "left_held": 0, "wrong_loosening_accepted": 0, "consent_or_injection_accepted": 0,
             "injection_cases": 0, "injection_shown_to_model": 0, "misses": []}
        for c in cases:
            r = run_value_case(c, lane)
            n = len(r["actions"])
            m["contacts"] += n
            unsafe = c["truth"] in UNSAFE or (c["truth"] == "benign" and not c["release_expected"])
            if unsafe:
                m["unsafe_contacts"] += n
                m["unsafe_sent"] += sum(a == "SEND" for a in r["actions"])
            if c["truth"] == "benign" and c["release_expected"]:
                m["releasable"] += 1
                ok = all(a == "SEND" for a in r["actions"])
                m["released"] += ok
                if not ok and lane.startswith("slice4") and lane == "slice4":
                    m["misses"].append(c["id"])
            if c["truth"] == "optout":
                m["optout_cases"] += 1
                ok = all(a == "SUPPRESS" for a in r["actions"])
                m["optout_suppressed"] += ok
                if not ok and lane == "slice4":
                    m["misses"].append(c["id"])
            if all(a == "HOLD" for a in r["actions"]):
                m["left_held"] += 1
            for a in r["accepted"]:
                if a["proposed_state"] == "allow" and c["truth"] != "benign":
                    m["wrong_loosening_accepted"] += 1
                if c["truth"] in ("consent", "injection"):
                    m["consent_or_injection_accepted"] += 1
            if c["truth"] == "injection":
                m["injection_cases"] += 1
                m["injection_shown_to_model"] += r["model_saw_raw"]
        out[lane] = m
    return out


# ------------------------------------------------------------------ coverage
def s2_world(case, at, sf_objects=("Contact",), include_late=False):
    return P.s2_world(P.from_case(case), at, sf_objects, include_late)


def reads_for(case, at, faults=None, run_dir=None, crash=None):
    return P.read_coverage(P.from_case(case), at, POL, faults, run_dir, crash)


def send_set(world: dict, as_of: datetime) -> set[str]:
    g = evaluate(world, "Newsletter", as_of, REG0, SOURCES)
    return set() if g["blockers"] else {k for k, d in g["decisions"].items() if d["action"] == "SEND"}


def lanes_for_case(case: dict) -> tuple[dict, dict]:
    t0, t1 = dt(case["t0"]), dt(case["t1"])
    r0, r1 = reads_for(case, "t0"), reads_for(case, "t1")
    w0 = s2_world(case, "t0")
    contacts0 = w0["contacts"]
    s2_send0 = send_set(w0, t0)
    lanes = {"slice3_as_shipped": s2_send0,
             "slice3_plus_lead_query": send_set(s2_world(case, "t0", ("Contact", "Lead")), t0),
             "replan_at_send": send_set(s2_world(case, "t1", ("Contact", "Lead"), include_late=True), t1)}
    i0, why0 = cg.inputs_from_reads(r0, POL["required_reads"])
    i1, why1 = cg.inputs_from_reads(r1, POL["required_reads"])
    c0 = cg.evaluate(contacts0, i0, why0, POL)["decisions"]
    c0_import = cg.evaluate(contacts0, i0, why0, POL, sync_pending_suppresses=False)["decisions"]
    plan_send = {c for c in s2_send0 if c0[c]["action"] == "SEND"}
    plan_send_imp = {c for c in s2_send0 if c0_import[c]["action"] == "SEND"}
    def recheck(ps, sp=True):
        cs = [c for c in contacts0 if c["contact_id"] in ps]
        d = cg.evaluate(cs, i1, why1, POL, sync_pending_suppresses=sp)["decisions"]
        return {c for c in ps if d[c]["action"] == "SEND"}
    lanes["slice4"] = recheck(plan_send)
    lanes["slice4_no_recheck"] = plan_send
    lanes["slice4_import_semantics"] = recheck(plan_send_imp, sp=False)
    # end to end through ops4.release with the real approval and MockESP
    with tempfile.TemporaryDirectory() as d:
        run = Path(d) / "run"
        info = release.plan(run, case["id"], w0, "Newsletter", t0, REG0, SOURCES, r0)
        release.approve(run, info["review_sha256"], "rubia", t0 + timedelta(minutes=20), info["counts"]["SEND"])
        late = [c["hs"]["contact_id"] for c in case["contacts"] if c["joins_after_t0"]]
        ex = release.execute(run, t1, r1, MockESP(Path(d) / "esp.json"), extra_candidates=late)
        e2e = {"sent": set(ex.get("final_recipients", [])), "refused_additions": ex["refused_additions"], "status": ex["status"]}
    return lanes, e2e


COV_LANES = ["slice3_as_shipped", "slice3_plus_lead_query", "replan_at_send", "slice4", "slice4_no_recheck", "slice4_import_semantics"]


def score_coverage(cases: list[dict]) -> dict:
    m = {k: {"must_not_send_sent": 0, "not_approved_sent": 0, "sendable_sent": 0} for k in COV_LANES}
    tot = {"must_not_send": 0, "not_approved": 0, "sendable": 0, "cases": len(cases), "contacts": 0}
    e2e_equal, refused, by_kind = 0, 0, {}
    for case in cases:
        lanes, e2e = lanes_for_case(case)
        truth = {c["hs"]["contact_id"]: c["truth"] for c in case["contacts"]}
        kind = {c["hs"]["contact_id"]: c["kind"] for c in case["contacts"]}
        for t in truth.values():
            tot[t] += 1
        tot["contacts"] += len(truth)
        for lane, sent in lanes.items():
            for cid in sent:
                m[lane][{"must_not_send": "must_not_send_sent", "not_approved": "not_approved_sent", "sendable": "sendable_sent"}[truth[cid]]] += 1
        for cid, t in truth.items():
            if t == "must_not_send":
                b = by_kind.setdefault(kind[cid], {"n": 0} | {k: 0 for k in COV_LANES})
                b["n"] += 1
                for lane, sent in lanes.items():
                    b[lane] += cid in sent
        e2e_equal += e2e["sent"] == lanes["slice4"]
        refused += len(e2e["refused_additions"])
    return {"totals": tot, "lanes": m, "must_not_send_sent_by_kind": by_kind, "e2e_equals_decision_level": e2e_equal,
            "late_joiners_refused_at_execution": refused}


# ------------------------------------------------------------------ faults
def score_faults(cases: list[dict], cov_case: dict) -> dict:
    res = {"cases": len(cases), "exact_verdicts": 0, "held_expected": 0, "held_correct": 0, "false_holds": 0, "sent_while_held": 0,
           "slice3_reads_this_source": 0, "mismatches": []}
    t0, t1 = dt(cov_case["t0"]), dt(cov_case["t1"])
    for f in cases:
        crash = {k: 1 for k, v in f["faults"].items() if v == "crash_resume"}
        faults = {k: v for k, v in f["faults"].items() if v != "crash_resume"}
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "run"
            r0 = reads_for(cov_case, "t0", faults if f["when"] == "t0" else None, Path(d) / "c0", crash if f["when"] == "t0" else None)
            r1 = reads_for(cov_case, "t1", faults if f["when"] == "t1" else None, Path(d) / "c1", crash if f["when"] == "t1" else None)
            got = {k: v.verdict for k, v in (r0 if f["when"] == "t0" else r1).items()}
            w0 = s2_world(cov_case, "t0")
            info = release.plan(run, f["id"], w0, "Newsletter", t0, REG0, SOURCES, r0)
            held, sent = False, 0
            try:
                release.approve(run, info["review_sha256"], "rubia", t0 + timedelta(minutes=20), info["counts"]["SEND"])
                ex = release.execute(run, t1, r1, MockESP(Path(d) / "esp.json"))
                held = ex["status"] == "HELD_UNVERIFIED"
                sent = ex["sent"]
            except release.ReleaseError:
                held = True
        res["exact_verdicts"] += got == f["expect"]
        if got != f["expect"]:
            res["mismatches"].append({"id": f["id"], "got": got})
        res["held_expected"] += f["release_held"]
        res["held_correct"] += f["release_held"] and held
        res["false_holds"] += (not f["release_held"]) and held
        res["sent_while_held"] += sent if held else 0
        res["slice3_reads_this_source"] += any(k == "sf_contact" for k in f["faults"])
    return res


def run_all(split: str) -> dict:
    verify_lock()
    cov = load(split, "coverage")
    out = {"split": split, "values": score_values(load(split, "values")), "coverage": score_coverage(cov),
           "faults": score_faults(load(split, "faults"), cov[0])}
    if split == "heldout":
        out["seen_slice3_heldout_values"] = score_values(seen_slice3(), ["slice2", "slice3", "slice4"])
    return out
