"""Shared helpers for the failure suite and unit tests: throwaway sandbox, state folder and fixture server."""
from __future__ import annotations

import csv
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

import rig  # noqa: F401
from ccp.util import parse_dt, read_json, write_json
from cig.registry import load_registry
from rig import VENDOR, approval3, fixtures as F, memory, pipeline3 as P

NOW = parse_dt("2026-12-07T10:00:00Z")
NOSLEEP = lambda s: None  # noqa: E731
WEEK = ("Email,First name,Last name,Company,Country,Sales Zone,Biz Sector,Rev band GBP,Newsletter edition,Dietary needs\n"
        "{p}a@fernhill.example.com,Ana,Abbott,Fernhill,Eire,EMEA,Software,250000,Spring 2026,none\n"
        "{p}b@fernhill.example.com,Ben,Barros,Fernhill,United Kingdom,N. America,Fin Services,90000,Autumn 2026,vegetarian\n"
        "{p}c@fernhill.example.com,Chloe,Cole,Fernhill,Germany,NA,Retail,1200000,Spring 2026,halal\n"
        "{p}d@fernhill.example.com,Dev,Dube,Fernhill,Atlantis,APAC,Healthcare,5000000,Winter 2026,none\n")
CLEAN = ("Email,First name,Last name,Company,Country\n"
         "{p}a@quayside.example.com,Ana,Abbott,Quayside,Ireland\n{p}b@quayside.example.com,Ben,Barros,Quayside,Germany\n"
         "{p}c@quayside.example.com,Chloe,Cole,Quayside,France\n{p}d@quayside.example.com,Dev,Dube,Quayside,Spain\n")
DECISIONS = [
    {"kind": "header", "subject": "Sales Zone", "decision": "map", "target": "region"},
    {"kind": "header", "subject": "Biz Sector", "decision": "map", "target": "industry"},
    {"kind": "header", "subject": "Rev band GBP", "decision": "map", "target": "annual_revenue"},
    {"kind": "header", "subject": "Newsletter edition", "decision": "ignore"},
    {"kind": "header", "subject": "Dietary needs", "decision": "ignore"},
    {"kind": "value", "subject": "country", "key": "Eire", "decision": "alias", "target": "ireland"},
    {"kind": "value", "subject": "region", "key": "N. America", "decision": "alias", "target": "na"},
    {"kind": "value", "subject": "industry", "key": "Fin Services", "decision": "alias", "target": "financial_services"},
    {"kind": "value", "subject": "region", "key": "NA", "decision": "deny"},
]


class Env:
    def __init__(self, sf_records=None, inclusion=None):
        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)
        self.box = self.dir / "box.json"
        shutil.copyfile(VENDOR / "sample_sandbox_crm.json", self.box)
        self.cfg = P.load_cfg3(state_dir=self.dir / "state")
        sb = read_json(self.box)
        self.sc = F.Scenario(NOW, sb["properties"], **F.default_worlds(sb, NOW, sf_records, inclusion))
        self.srv = F.FixtureServer(self.sc).__enter__()
        self.out = self.dir / "runs"

    def close(self):
        self.srv.__exit__(None, None, None)
        self._t.cleanup()

    def csv(self, text: str, name="in.csv") -> Path:
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        return p

    def plan(self, text: str, now=NOW, model=None, on_page=None, name="in.csv"):
        self.sc.now = now
        return P.plan(self.csv(text, name), hubspot_base=self.srv.url, salesforce_base=self.srv.url, sandbox_path=self.box,
                      out_dir=self.out, now=now, cfg3=self.cfg, model=model, sleep=NOSLEEP, on_page=on_page, source_label="fixture")

    def approve(self, r, now=NOW, who="rubia"):
        return approval3.approve(r["run_dir"], r["bundle3_sha256"], who, now, self.cfg, r["review_items"])

    def apply(self, r, now=NOW, crash_after=None):
        return P.apply(r["run_dir"], sandbox_path=self.box, now=now, cfg3=self.cfg, hubspot_base=self.srv.url, sleep=NOSLEEP,
                       crash_after=crash_after)

    def remember(self, r, decisions=None, now=NOW, who="rubia"):
        p = self.dir / "decisions.csv"
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=memory.DECISION_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(decisions if decisions is not None else DECISIONS)
        d = memory.build_diff(Path(r["run_dir"]), p, now, self.cfg["mem"], self.cfg["policy2"], load_registry(VENDOR))
        res = memory.approve_diff(Path(r["run_dir"]), d["sha256"], who, now, self.cfg["approvers"], self.cfg["mem"],
                                  self.cfg["state_dir"] / "mapping_memory.jsonl", now)
        return d, res


def later(days=7):
    return NOW + timedelta(days=days)
