"""Read-only connector contracts for HubSpot-, Salesforce- and ESP-shaped sources, judged by each source's OWN clock.

Slice 2 trusted a manifest of "last successful sync" that the export job wrote about itself. Here the evidence comes
from the source:
  server_time   the HTTP Date header of the source's own response
  watermark     the newest record-level timestamp (HubSpot lastmodifieddate, Salesforce SystemModstamp, ESP event_time)
A snapshot is ACCEPTED (verdict OK) only if all of these hold, checked in this order:
  FETCH_FAILED        a request still failed after bounded retries (429 honours Retry-After; 5xx backs off)
  FUTURE_TIMESTAMP    a record is later than the source's own Date header plus skew
  SNAPSHOT_DRIFT      a record changed after the first page was served (pagination is not a snapshot); re-fetch up to
                      max_passes, then refuse
  TRUNCATED_SUSPECT   fewer records than the source's reported total, or below min_count_ratio of the last accepted count
  STALE_LAG           (ESP only) server_time minus watermark exceeds max_event_lag_hours
  STALE_REGRESSION    the watermark is older than the last accepted watermark (a lagging replica or cache)
Equal watermarks are fine: a quiet CRM is not a stale CRM. Only an OK snapshot advances the state file and earns a
manifest entry (the snapshot's server_time); anything else leaves the manifest entry missing, so slice 2's freshness
gate blocks the campaign (SOURCE_SYNC_MISSING). Nothing here writes to a source: GET only.
Crash resume: after every page a checkpoint holds the cursor and records so far; a new run resumes from it if it is
younger than resume_ttl_minutes (by the source's clock), otherwise restarts from page one.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

from . import ROOT  # noqa: F401
from cpo.util import canonical_json, parse_dt  # noqa: E402

FMT = "%Y-%m-%dT%H:%M:%SZ"
TS_FIELD = {"hubspot": "lastmodifieddate", "salesforce": "SystemModstamp", "esp": "event_time"}
DEFAULT_PATH = {"hubspot": "/crm/v3/objects/{collection}", "salesforce": "/services/data/v59.0/query?q=" +
                quote("SELECT Id, Email, HasOptedOutOfEmail, SystemModstamp FROM Contact ORDER BY SystemModstamp"),
                "esp": "/v3/events"}


class SimulatedCrash(Exception):
    """Raised by a test hook to simulate the process dying between pages."""


class FetchFailed(Exception):
    pass


@dataclass
class Result:
    source: str
    collection: str
    verdict: str
    detail: str = ""
    records: list = field(default_factory=list)
    server_time: str = ""
    watermark: str = ""
    passes: int = 0
    requests: int = 0
    resumed: bool = False
    sleeps: list = field(default_factory=list)

    def evidence(self) -> dict:
        return {"source": self.source, "collection": self.collection, "verdict": self.verdict, "detail": self.detail,
                "records": len(self.records), "server_time": self.server_time, "watermark": self.watermark,
                "passes": self.passes, "requests": self.requests, "resumed": self.resumed}


def _ts(s) -> datetime | None:
    return parse_dt(str(s)) if s else None


class Connector:
    def __init__(self, source: str, base_url: str, policy: dict, state_path, sleep=None, checkpoint_dir=None,
                 on_page=None):
        if source not in TS_FIELD:
            raise ValueError(f"unknown source {source}")
        self.source, self.base, self.pol = source, base_url.rstrip("/"), policy
        self.state_path = Path(state_path)
        self.sleep = sleep or time.sleep
        self.ckpt_dir = Path(checkpoint_dir) if checkpoint_dir else None
        self.on_page = on_page  # test hook: called with (page_number) after each page is checkpointed
        self.sleeps: list[float] = []
        self.requests = 0

    # ---- state (last ACCEPTED snapshot per collection)
    def _state(self) -> dict:
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def _save_state(self, key: str, watermark: str, count: int, server_time: str):
        st = self._state()
        st[key] = {"watermark": watermark, "count": count, "server_time": server_time}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n")

    # ---- HTTP with bounded retries
    def _get(self, url: str) -> tuple[dict, datetime]:
        attempt = 0
        while True:
            self.requests += 1
            try:
                req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    date = parsedate_to_datetime(r.headers["Date"]).astimezone(timezone.utc)
                    return json.loads(r.read().decode()), date
            except urllib.error.HTTPError as e:
                code = e.code
                retry_after = e.headers.get("Retry-After") if e.headers else None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                code, retry_after = 599, None
            if code not in (429, 500, 502, 503, 504, 599):
                raise FetchFailed(f"HTTP {code} is not retryable")
            attempt += 1
            if attempt > self.pol["max_retries_per_request"]:
                raise FetchFailed(f"HTTP {code} after {attempt - 1} retries")
            if code == 429 and retry_after and str(retry_after).strip().isdigit():
                wait = min(float(retry_after), self.pol["retry_after_cap_seconds"])
            else:
                wait = min(self.pol["backoff_base_seconds"] * 2 ** (attempt - 1), self.pol["backoff_cap_seconds"])
            self.sleeps.append(wait)
            self.sleep(wait)

    # ---- page parsers: return (records, next_cursor, total, page_server_time)
    def _page(self, collection: str, cursor: str | None):
        if self.source == "hubspot":
            url = self.base + DEFAULT_PATH["hubspot"].format(collection=collection) + "?limit=100" + (f"&after={cursor}" if cursor else "")
        elif self.source == "salesforce":
            url = self.base + (cursor if cursor else DEFAULT_PATH["salesforce"])
        else:
            url = self.base + DEFAULT_PATH["esp"] + "?limit=100" + (f"&cursor={cursor}" if cursor else "")
        body, date = self._get(url)
        if self.source == "hubspot":
            recs = [{"id": r["id"], **r["properties"], "_ts": r["properties"].get("lastmodifieddate", "")} for r in body.get("results", [])]
            nxt = (body.get("paging") or {}).get("next", {}).get("after")
            total = None
        elif self.source == "salesforce":
            recs = [{**{k: v for k, v in r.items()}, "_ts": r.get("SystemModstamp", "")} for r in body.get("records", [])]
            nxt, total = body.get("nextRecordsUrl"), body.get("totalSize")
        else:
            recs = [{**e, "_ts": e.get("event_time", "")} for e in body.get("events", [])]
            nxt, total = body.get("next_cursor"), body.get("total")
        return recs, nxt, total, date

    # ---- one full pass with checkpoint/resume
    def _pass(self, collection: str, pass_no: int):
        key = f"{self.source}:{collection}"
        ck = (self.ckpt_dir / f"{self.source}_{collection}.json") if self.ckpt_dir else None
        recs, cursor, started, total, resumed, page_no = [], None, None, None, False, 0
        if ck and ck.exists():
            c = json.loads(ck.read_text())
            age_ok = True
            if c.get("snapshot_start"):
                # resume only if the checkpoint is young by the source's own clock (checked on the next response)
                resumed = True
                recs, cursor, started, page_no = c["records"], c["cursor"], _ts(c["snapshot_start"]), c["page"]
        first = True
        while True:
            page, nxt, tot, date = self._page(collection, cursor)
            if started is None:
                started = date
            elif resumed and first:
                if (date - started) > timedelta(minutes=self.pol["resume_ttl_minutes"]):
                    # checkpoint too old to trust as one snapshot: restart from page one
                    recs, cursor, started, resumed, page_no = [], None, date, False, 0
                    first = False
                    page, nxt, tot, date = self._page(collection, None)
            first = False
            recs += page
            total = tot if tot is not None else total
            page_no += 1
            if len(recs) > self.pol["page_safety_limit"] * 100:
                raise FetchFailed("page safety limit")
            if nxt is None:
                break
            cursor = nxt
            if ck:
                ck.parent.mkdir(parents=True, exist_ok=True)
                ck.write_text(json.dumps({"records": recs, "cursor": cursor, "snapshot_start": started.strftime(FMT),
                                          "page": page_no}) + "\n")
            if self.on_page:
                self.on_page(page_no)
        if ck and ck.exists():
            ck.unlink()  # our own checkpoint file, written above
        return recs, started, date, total, resumed

    def fetch(self, collection: str = "contacts") -> Result:
        key = f"{self.source}:{collection}"
        pol = self.pol
        res = Result(self.source, collection, "OK")
        recs, started, last_date, total, resumed = [], None, None, None, False
        try:
            for pass_no in range(1, pol["max_passes"] + 1):
                res.passes = pass_no
                recs, started, last_date, total, r = self._pass(collection, pass_no)
                resumed = resumed or r
                skew = timedelta(minutes=pol["future_skew_minutes"])
                if any(_ts(x["_ts"]) and _ts(x["_ts"]) > last_date + skew for x in recs):
                    break  # a record from the future is judged below as FUTURE_TIMESTAMP, not as drift
                drift = [x for x in recs if (_ts(x["_ts"]) and _ts(x["_ts"]) > started)]
                if not drift:
                    break
                if pass_no == pol["max_passes"]:
                    return self._done(res, "SNAPSHOT_DRIFT", f"{len(drift)} record(s) changed after the first page in all {pass_no} passes", recs, last_date, resumed)
        except FetchFailed as e:  # SimulatedCrash is deliberately not caught: it models the process dying
            return self._done(res, "FETCH_FAILED", str(e), [], None, resumed)
        server_time = last_date
        skew = timedelta(minutes=pol["future_skew_minutes"])
        stamps = [_ts(x["_ts"]) for x in recs]
        if any(t is None for t in stamps):
            return self._done(res, "TIMESTAMP_MISSING", "a record has no parseable own timestamp", recs, server_time, resumed)
        wm = max(stamps) if stamps else None
        prior = self._state().get(key)
        if wm and wm > server_time + skew:
            return self._done(res, "FUTURE_TIMESTAMP", f"newest record {wm.strftime(FMT)} is after source time {server_time.strftime(FMT)}", recs, server_time, resumed)
        if total is not None and len(recs) < total:
            return self._done(res, "TRUNCATED_SUSPECT", f"fetched {len(recs)} of reported total {total}", recs, server_time, resumed)
        if prior and len(recs) < pol["min_count_ratio_vs_prior"] * prior["count"]:
            return self._done(res, "TRUNCATED_SUSPECT", f"{len(recs)} records vs {prior['count']} last accepted", recs, server_time, resumed)
        lag_h = pol["max_event_lag_hours"].get(self.source)
        if lag_h is not None and wm is not None and (server_time - wm) > timedelta(hours=lag_h):
            return self._done(res, "STALE_LAG", f"newest event is {(server_time - wm).total_seconds() / 3600:.1f}h behind source time, limit {lag_h}h", recs, server_time, resumed)
        if prior and wm and wm < _ts(prior["watermark"]):
            return self._done(res, "STALE_REGRESSION", f"watermark {wm.strftime(FMT)} is older than last accepted {prior['watermark']}", recs, server_time, resumed)
        if not recs:
            return self._done(res, "TRUNCATED_SUSPECT", "empty snapshot", recs, server_time, resumed)
        res = self._done(res, "OK", "", recs, server_time, resumed)
        self._save_state(key, res.watermark, len(recs), res.server_time)
        return res

    def _done(self, res: Result, verdict: str, detail: str, recs: list, server_time, resumed: bool) -> Result:
        res.verdict, res.detail, res.records, res.resumed = verdict, detail, recs, resumed
        res.server_time = server_time.strftime(FMT) if server_time else ""
        stamps = [_ts(x["_ts"]) for x in recs if _ts(x.get("_ts"))]
        res.watermark = max(stamps).strftime(FMT) if stamps else ""
        res.requests, res.sleeps = self.requests, list(self.sleeps)
        if verdict != "OK":
            res.records = [] if verdict in ("FETCH_FAILED",) else recs
        return res


def esp_latest_status(records: list, registry: dict) -> list[dict]:
    """Collapse ESP events to one status row per address: the latest by event_time (arrival order is ignored).
    On an exact time tie the most restrictive state wins (block, then unknown, then allow)."""
    from fcg.values import classify, norm_address
    rank = {"block": 0, "unknown": 1, "allow": 2}
    best: dict[str, dict] = {}
    for e in records:
        a, ok = norm_address(e.get("email"))
        if not a:
            continue
        t = _ts(e["_ts"])
        r = rank[classify("esp_status", e.get("type"), registry)["state"]]
        cur = best.get(a)
        if cur is None or (t, -r) > (cur["t"], -cur["r"]):
            best[a] = {"t": t, "r": r, "email": e.get("email"), "status": e.get("type")}
    return [{"email": v["email"], "status": v["status"], "updated_at": v["t"].strftime(FMT)} for _, v in sorted(best.items())]
