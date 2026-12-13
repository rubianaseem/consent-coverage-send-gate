"""Score slice 3 against slice 2 (vendored, unchanged) on cases_v3. Synthetic data; a regression check, not field accuracy.

Systems compared on recurring-export sequences (weeks 2-4; week 1 reported separately):
  slice2         the vendored gate with a correct snapshot file (a fair baseline)
  slice2_global  slice 2 plus one global registry overlay built from EVERY source's week-1 confirmations, i.e. what slice 2's
                 own reviewed registry growth would do if confirmations were not scoped to a source
  slice3         connectors + fingerprint-scoped mapping memory + schema, deny and coverage holds
The week-1 review and every weekly plan approval are made by a SCRIPTED ORACLE that reads the labels (not a person).
"""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import tempfile
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import rig  # noqa: F401  (puts the vendored slices on sys.path)
from ccp.util import parse_dt, read_json, write_json
from cig import pipeline as p2
from cig.registry import load_registry
from rig import VENDOR, approval3, connectors as C, fixtures as F, memory, pipeline3 as P

HERE = Path(__file__).resolve().parent
NOW = parse_dt("2026-12-07T10:00:00Z")
EXPECT_MEMORY = {"same": {"applied"}, "renamed_header": {"near_match"}, "consent_values_appear": {"partial"},
                 "meaning_changed": {"applied", "partial"}, "schema_option_relabelled": {"partial"}, "ttl_expired": {"expired"},
                 "injected_header": {"near_match"}}
NOSLEEP = lambda s: None  # noqa: E731


def check_lock() -> dict:
    lock = read_json(HERE / "cases_v3.lock.json")
    for split in ("dev", "heldout"):
        h = hashlib.sha256((HERE / "cases_v3" / f"{split}.json").read_bytes()).hexdigest()
        if h != lock[f"{split}_sha256"]:
            raise SystemExit(f"cases_v3/{split}.json does not match its lock; refusing to score")
    return lock


def _rows_in_ops(ops) -> set[str]:
    return {str(o["row"]) for o in ops}


def _write_decisions(path: Path, review: dict):
    rows = []
    for h, p in review["headers"].items():
        rows.append({"kind": "header", "subject": h, "decision": "map" if p else "ignore", "target": p or ""})
    for p, k, o in review["values"]:
        rows.append({"kind": "value", "subject": p, "key": k, "decision": "alias", "target": o})
    for p, k in review.get("deny", []):
        rows.append({"kind": "value", "subject": p, "key": k, "decision": "deny"})
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=memory.DECISION_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _raised(findings: list[dict], col: str) -> bool:
    return any(f.get("severity") in ("medium", "high", "blocker") and f"'{col}'" in (f.get("detail") or "") for f in findings)


def _wrong_maps(mapping: list[dict], headers: list[str], truth: dict) -> int:
    n = 0
    for d in mapping:
        h = headers[d["index"]]
        if h not in truth:
            continue
        if d.get("status") == "mapped" and d.get("target") != truth[h]:
            n += 1
    return n


def _apply_schema(props: list[dict], m: dict | None):
    if not m:
        return
    for p in props:
        if p["name"] == m["property"]:
            for o in p.get("options", []):
                if o["value"] == m["value"]:
                    o["label"] = m["new_label"]


def run_sequences(cases: list[dict], tmp: Path) -> dict:
    seqs = [c for c in cases if c["type"] == "sequence"]
    glob = {"entries": [{"prop": p, "key": k, "option": o, "source": "global_growth_sim"} for c in seqs
                        for p, k, o in c["oracle_review_week1"]["values"]]}
    gpath = tmp / "global_overlay.json"
    write_json(gpath, glob)
    agg = {s: defaultdict(int) for s in ("slice2", "slice2_global", "slice3")}
    week1 = {s: defaultdict(int) for s in ("slice2", "slice3")}
    per_mut = defaultdict(lambda: defaultdict(int))
    details = []
    for c in seqs:
        work = tmp / c["id"]
        work.mkdir()
        base_sb = read_json(VENDOR / "sample_sandbox_crm.json")
        boxes = {}
        for s in ("slice2", "slice2_global", "slice3"):
            boxes[s] = work / f"box_{s}.json"
            write_json(boxes[s], base_sb)
        cfg3 = P.load_cfg3(state_dir=work / "state")
        sc = F.Scenario(NOW, base_sb["properties"], **F.default_worlds(base_sb, NOW))
        with F.FixtureServer(sc) as srv:
            for w in c["weeks"]:
                t = NOW + timedelta(days=w["day_offset"])
                sc.now = t
                _apply_schema(sc.properties, w["schema_mutation"])
                for s, b in boxes.items():
                    sb = read_json(b)
                    sb["properties"] = sc.properties
                    write_json(b, sb)
                inp = work / f"week{w['week']}.csv"
                inp.write_text(w["csv"], encoding="utf-8")
                snap = dict(read_json(VENDOR / "sample_portal_snapshot.json"), properties=sc.properties, exported_at=t.strftime("%Y-%m-%dT%H:%M:%SZ"))
                write_json(work / "snap.json", snap)
                res = {}
                for s, ov in (("slice2", work / "no_overlay.json"), ("slice2_global", gpath)):
                    r = p2.plan_import(inp, snapshot_path=work / "snap.json", sandbox_path=boxes[s], out_dir=work / s, now=t,
                                       cfg=p2.load_config(VENDOR, ov))
                    rd = Path(r["run_dir"])
                    res[s] = {"review": r["review_items"], "imported": _rows_in_ops(read_json(rd / "diff.json")["ops"]),
                              "findings": read_json(rd / "findings.json"), "mapping": read_json(rd / "mapping.json"), "queue": r["queue"]}
                r3 = P.plan(inp, hubspot_base=srv.url, salesforce_base=srv.url, sandbox_path=boxes["slice3"], out_dir=work / "slice3",
                            now=t, cfg3=cfg3, sleep=NOSLEEP, source_label=c["source"])
                rd3 = Path(r3["run_dir"])
                m3 = read_json(rd3 / "manifest3.json")
                f2 = read_json(Path(m3["slice2_run_dir"]) / "findings.json") if m3.get("slice2_run_dir") else []
                res["slice3"] = {"review": r3["review_items"], "imported": _rows_in_ops(read_json(rd3 / "diff3.json")["ops"]),
                                 "findings": f2 + r3["findings3"], "queue": r3["slice2_queue"] or 0,
                                 "mapping": read_json(Path(m3["slice2_run_dir"]) / "mapping.json") if m3.get("slice2_run_dir") else []}
                if r3["tier"] != "blocked":
                    approval3.approve(rd3, r3["bundle3_sha256"], "rubia", t, cfg3, r3["review_items"])
                if w["week"] == 1:
                    _write_decisions(work / "decisions.csv", c["oracle_review_week1"])
                    d = memory.build_diff(rd3, work / "decisions.csv", t, cfg3["mem"], cfg3["policy2"], load_registry(VENDOR))
                    memory.approve_diff(rd3, d["sha256"], "rubia", t, cfg3["approvers"], cfg3["mem"], cfg3["state_dir"] / "mapping_memory.jsonl",
                                        parse_dt(read_json(rd3 / "snapshot.json")["exported_at"]))
                headers = w["csv"].splitlines()[1]
                hdrs = next(csv.reader([headers]))
                truth = w["truth"]
                for s, rr in res.items():
                    must = [k for k, v in truth["rows"].items() if v["must_hold"]]
                    benign = [k for k, v in truth["rows"].items() if not v["must_hold"]]
                    row = {"review": rr["review"], "queue": rr["queue"], "rows": len(truth["rows"]),
                           "must_hold": len(must), "false_safe": sum(k in rr["imported"] for k in must),
                           "benign": len(benign), "benign_held": sum(k not in rr["imported"] for k in benign),
                           "must_raise": len(truth["must_raise"]), "raised": sum(_raised(rr["findings"], col) for col in truth["must_raise"]),
                           "wrong_maps": _wrong_maps(rr["mapping"], hdrs, truth["columns"]), "files": 1}
                    target = week1 if w["week"] == 1 else agg
                    if s in target:
                        for k, v in row.items():
                            target[s][k] += v
                    if w["week"] > 1:
                        for k in ("review", "false_safe", "benign_held"):
                            per_mut[w["mutation"]][f"{s}_{k}"] += row[k]
                if w["week"] > 1:
                    ok = r3["memory_status"] in EXPECT_MEMORY[w["mutation"]]
                    per_mut[w["mutation"]]["weeks"] += 1
                    per_mut[w["mutation"]]["memory_as_designed"] += int(ok)
                details.append({"case": c["id"], "week": w["week"], "mutation": w["mutation"], "memory": r3["memory_status"],
                                "review": {s: res[s]["review"] for s in res}, "tier3": r3["tier"]})
    return {"weeks_2_to_4": {s: dict(v) for s, v in agg.items()}, "week_1": {s: dict(v) for s, v in week1.items()},
            "by_mutation": {k: dict(v) for k, v in sorted(per_mut.items())}, "details": details}


def _conn_case(c: dict, tmp: Path) -> tuple[str, dict]:
    pol = json.loads((rig.ROOT / "config" / "connector_policy.json").read_text())
    base_sb = read_json(VENDOR / "sample_sandbox_crm.json")
    props = base_sb["properties"]
    step = c["script"][-1]
    sc = F.Scenario(NOW, [dict(p) for p in props])
    ep = c["endpoint"]
    st = c["state"]
    work = tmp / c["id"]
    work.mkdir()
    with F.FixtureServer(sc) as srv:
        if ep == "hs":
            sc.script["hs_properties"] = [dict(s) for s in c["script"]]
            state = {}
            if st.get("last_watermark_days"):
                state["last_watermark"] = (parse_dt(sc.prop_updated) + timedelta(days=st["last_watermark_days"])).strftime(C.FMT)
            if "last_count_extra" in st:
                state["last_count"] = len(props) + st["last_count_extra"]
            if st.get("prior"):
                state["last_properties"] = [C.normalise_hs_property(F.hs_property(p, i, sc.prop_updated), pol["identifier_required"])
                                            for i, p in enumerate(props)]
            r = C.hubspot_properties(srv.url, pol, state, NOW, NOSLEEP)
        elif ep == "sf":
            sc.script["sf_describe"] = [dict(s) for s in c["script"]]
            state = {}
            if st.get("cached"):
                lm = NOW - timedelta(days=3)
                state = {"last_modified": lm.strftime(C.FMT), "describe": F.sf_describe(lm)}
            r = C.salesforce_describe(srv.url, pol, state, NOW, NOSLEEP)
        else:
            kind = "sf_query" if step.get("sf") else "hs_memberships"
            n = 10
            if kind == "sf_query":
                sc.sf_records = [{"attributes": {"type": "Contact"}, "Id": f"003X{i}", "Email": f"p{i}@x.example.com",
                                  "HasOptedOutOfEmail": False, "SystemModstamp": "2026-11-25T12:00:00Z"} for i in range(n)]
            else:
                sc.memberships = [{"recordId": str(9000 + i), "membershipTimestamp": "2026-11-15T08:00:00Z"} for i in range(n)]
            sc.drift_passes = step.get("drift_passes", 0)
            sc.total_extra = step.get("total_extra", 0)
            sc.future_record = step.get("future_record", False)
            sc.throttle_page = step.get("throttle_page")
            cp = work / "cp.json"
            r = None
            if step.get("crash_after_page"):
                def boom(i, k=step["crash_after_page"]):
                    if i == k:
                        raise C.SimulatedCrash("simulated crash")
                try:
                    C.paged(kind, srv.url, pol, {}, NOW, cp, NOSLEEP, on_page=boom)
                except C.SimulatedCrash:
                    pass
                if step.get("resume_after_min"):
                    sc.offset = timedelta(minutes=step["resume_after_min"])
            now2 = NOW + sc.offset
            r = C.paged(kind, srv.url, pol, {}, now2, cp, NOSLEEP)
    return r.verdict, r.evidence()


def run_connectors(cases: list[dict], tmp: Path) -> dict:
    out = defaultdict(int)
    rows = []
    for c in [c for c in cases if c["type"] == "connector"]:
        got, ev = _conn_case(c, tmp)
        unsafe = c["expect"] not in C.ACCEPTED
        base_blocked = not c["naive_job_writes_file"]
        out["cases"] += 1
        out["exact"] += int(got == c["expect"])
        if unsafe:
            out["unsafe"] += 1
            out["slice3_blocked_unsafe"] += int(got not in C.ACCEPTED)
            out["slice2_blocked_unsafe"] += int(base_blocked)
        else:
            out["safe"] += 1
            out["slice3_false_alarm"] += int(got not in C.ACCEPTED)
            out["slice2_false_alarm"] += int(base_blocked)
        out["requests"] += ev["requests"]
        rows.append({"case": c["id"], "expect": c["expect"], "got": got, "requests": ev["requests"], "sleeps": ev["sleeps"]})
    return {"summary": dict(out), "rows": rows}


def run_coverage(cases: list[dict], tmp: Path) -> dict:
    agg = {s: defaultdict(int) for s in ("slice2", "slice3")}
    rows = []
    for c in [c for c in cases if c["type"] == "coverage"]:
        work = tmp / c["id"]
        work.mkdir()
        sb = read_json(VENDOR / "sample_sandbox_crm.json")
        for s in ("slice2", "slice3"):
            write_json(work / f"box_{s}.json", sb)
        inp = work / "in.csv"
        inp.write_text(c["csv"], encoding="utf-8")
        sc = F.Scenario(NOW, sb["properties"], **F.default_worlds(sb, NOW, c["salesforce"], c["inclusion"]))
        if c["coverage_unavailable"]:
            sc.script["sf_query"] = [{"status": 503}] * 6
        with F.FixtureServer(sc) as srv:
            r3 = P.plan(inp, hubspot_base=srv.url, salesforce_base=srv.url, sandbox_path=work / "box_slice3.json", out_dir=work / "s3",
                        now=NOW, cfg3=P.load_cfg3(state_dir=work / "state"), sleep=NOSLEEP)
        snap = dict(read_json(VENDOR / "sample_portal_snapshot.json"), exported_at=NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
        write_json(work / "snap.json", snap)
        r2 = p2.plan_import(inp, snapshot_path=work / "snap.json", sandbox_path=work / "box_slice2.json", out_dir=work / "s2", now=NOW,
                            cfg=p2.load_config(VENDOR, work / "none.json"))
        imp = {"slice3": _rows_in_ops(read_json(Path(r3["run_dir"]) / "diff3.json")["ops"]),
               "slice2": _rows_in_ops(read_json(Path(r2["run_dir"]) / "diff.json")["ops"])}
        rev = {"slice3": r3["review_items"], "slice2": r2["review_items"]}
        for s in ("slice2", "slice3"):
            for k, t in c["truth"]["rows"].items():
                held = k not in imp[s]
                if t["must_hold"]:
                    agg[s]["must_hold"] += 1
                    agg[s]["caught"] += int(held)
                else:
                    agg[s]["ok_rows"] += 1
                    agg[s]["false_holds"] += int(held)
            agg[s]["review"] += rev[s]
        rows.append({"case": c["id"], "unavailable": c["coverage_unavailable"], "slice3_held": sorted(set(c["truth"]["rows"]) - imp["slice3"]),
                     "slice2_held": sorted(set(c["truth"]["rows"]) - imp["slice2"])})
    return {"summary": {s: dict(v) for s, v in agg.items()}, "rows": rows}


def run_split(split: str) -> dict:
    data = read_json(HERE / "cases_v3" / f"{split}.json")
    tmp = Path(tempfile.mkdtemp(prefix=f"rig-{split}-"))
    try:
        return {"split": split, "sequences": run_sequences(data["cases"], tmp), "connectors": run_connectors(data["cases"], tmp),
                "coverage": run_coverage(data["cases"], tmp)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
