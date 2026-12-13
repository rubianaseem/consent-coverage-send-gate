"""Shared helpers for the failure suite and unit tests: a throwaway copy of the repo (so scenarios can edit validators or configs
without touching the real files), a plan runner and a standard approval."""
from __future__ import annotations

import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

from ccp.util import parse_dt, sha256_file
from cig import pipeline as p2

ROOT = Path(__file__).resolve().parent.parent
NOW = parse_dt("2026-11-29T10:00:00Z")
COPY = ["cig", "ccp", "config", "slice1", "sample_portal_snapshot.json", "sample_sandbox_crm.json"]


class Env:
    def __init__(self):
        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)
        self.root = self.dir / "repo"
        self.root.mkdir()
        for n in COPY:
            src = ROOT / n
            if src.is_dir():
                shutil.copytree(src, self.root / n, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copyfile(src, self.root / n)
        self.box = self.dir / "box.json"
        shutil.copyfile(self.root / "sample_sandbox_crm.json", self.box)
        self.out = self.dir / "runs"
        self.overlay = self.dir / "overlay.json"

    def cfg(self):
        return p2.load_config(self.root, self.overlay)

    def csv(self, text: str, name="in.csv", encoding="utf-8") -> Path:
        p = self.dir / name
        p.write_bytes(text.encode(encoding))
        return p

    def plan(self, path, now=NOW, model=None, kind="import", **kw):
        fn = p2.plan_import if kind == "import" else p2.plan_request
        return fn(path, snapshot_path=self.root / "sample_portal_snapshot.json", sandbox_path=self.box, out_dir=self.out, now=now,
                  cfg=self.cfg(), model=model, **kw)

    def approve(self, res, who="rubia", now=NOW, ack=None):
        return p2.approve_run(res["run_dir"], sha256_file(Path(res["run_dir"]) / "review_bundle.json"), who, now, self.cfg(),
                              res["review_items"] if ack is None else ack)

    def close(self):
        self._t.cleanup()


def later(hours: float):
    return NOW + timedelta(hours=hours)


CLEAN = ("Email,First Name,Last Name,Company,Job Title,Country\n"
         "a.one@pinecrest.example.com,Ann,One,Pinecrest Ltd,Manager,United Kingdom\n"
         "b.two@pinecrest.example.com,Bo,Two,Pinecrest Ltd,Director,Ireland\n"
         "c.three@pinecrest.example.com,Cy,Three,Pinecrest Ltd,Head of Ops,Germany\n")
