"""Read-only connectors for schema snapshots and sync-coverage inputs, judged by each source's OWN clock.

Slice 1 and 2 read a snapshot file whose exported_at was written by whoever exported it. Here every snapshot comes from a
GET against the source (a local fixture server in this repo) and is accepted only if these checks pass, in this order:
  FETCH_FAILED          still failing after bounded retries (429 honours Retry-After up to a cap; 5xx and bad JSON back off)
  QUARANTINED_METADATA  a property label, option label or description is instruction-shaped (metadata is untrusted too)
  FUTURE_TIMESTAMP      a record or property timestamp is later than the source's own Date header plus skew
  STALE_SERVER_DATE     the response's Date header is older than max_server_age_minutes (a cache or replayed export)
  SYNC_FIELD_MISSING    (Salesforce) a field the opt-out sync depends on is missing or changed type
  SNAPSHOT_DRIFT        (paged reads) a record changed after page 1 was served; re-read up to max_passes, then refuse
  TRUNCATED_SUSPECT     fewer records than the source's reported total, or below min_count_ratio of the last accepted count
  STALE_REGRESSION      the newest timestamp is older than the last accepted one (a lagging replica or cache)
Accepted verdicts: OK, OK_SCHEMA_CHANGED (accepted, with a diff against the last accepted snapshot), OK_NOT_MODIFIED (Salesforce
304 for a cached describe), OK_RESUMED (a paged read finished from a checkpoint). Only accepted snapshots update the state file.
Crash resume: paged reads write a checkpoint after every page; a new run resumes if the checkpoint is younger than
resume_ttl_minutes by the source's clock, otherwise restarts from page one.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

from ccp.untrusted import screen
from ccp.util import parse_dt, sha256_obj

FMT = "%Y-%m-%dT%H:%M:%SZ"
ACCEPTED = {"OK", "OK_SCHEMA_CHANGED", "OK_NOT_MODIFIED", "OK_RESUMED"}
SOQL_PATH = "/services/data/v59.0/query?q=" + quote("SELECT Id, Email, HasOptedOutOfEmail, SystemModstamp FROM Contact")


class FetchFailed(Exception):
    pass


class SimulatedCrash(Exception):
    """Raised by a test hook to simulate the process dying between pages."""


@dataclass
class Result:
    source: str
    verdict: str
    detail: str = ""
    data: object = None
    server_time: str = ""
    watermark: str = ""
    requests: int = 0
    passes: int = 0
    resumed: bool = False
    sleeps: list = field(default_factory=list)
    diff: list = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.verdict in ACCEPTED

    def evidence(self) -> dict:
        n = len(self.data) if isinstance(self.data, list) else (len(self.data.get("properties", [])) if isinstance(self.data, dict) else 0)
        return {"source": self.source, "verdict": self.verdict, "detail": self.detail, "records": n, "server_time": self.server_time,
                "watermark": self.watermark, "requests": self.requests, "passes": self.passes, "resumed": self.resumed,
                "sleeps": self.sleeps, "diff": self.diff}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(FMT)


class Http:
    """GET-only client with bounded retries. `sleep` is injectable so tests never wait."""

    def __init__(self, base: str, policy: dict, sleep=None):
        self.base, self.pol = base.rstrip("/"), policy
        self.sleep = sleep or time.sleep
        self.requests = 0
        self.sleeps: list[float] = []

    def get(self, path: str, headers: dict | None = None) -> tuple[int, dict, object]:
        url = path if path.startswith("http") else self.base + path
        last = "no attempt"
        for attempt in range(1, self.pol["max_attempts"] + 1):
            self.requests += 1
            req = urllib.request.Request(url, headers=dict(headers or {}, Accept="application/json"), method="GET")
            try:
                with urllib.request.urlopen(req, timeout=self.pol["timeout_s"]) as resp:
                    status, hdrs, raw = resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as exc:
                status, hdrs, raw = exc.code, dict(exc.headers or {}), exc.read() if exc.fp else b""
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                status, hdrs, raw, last = 0, {}, b"", f"connection: {type(exc).__name__}"
            if status == 304:
                return status, hdrs, None
            if status == 429:
                ra = float(hdrs.get("Retry-After", "1") or 1)
                if ra > self.pol["max_retry_after_s"]:
                    raise FetchFailed(f"429 with Retry-After {ra:.0f}s above the {self.pol['max_retry_after_s']}s cap")
                last = "429"
                self._wait(ra)
                continue
            if status == 0 or status >= 500:
                last = last if status == 0 else f"HTTP {status}"
                self._wait(min(self.pol["max_delay_s"], self.pol["base_delay_s"] * 2 ** (attempt - 1)))
                continue
            if status >= 400:
                raise FetchFailed(f"HTTP {status} (not retried)")
            try:
                return status, hdrs, json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                last = "malformed JSON"
                self._wait(min(self.pol["max_delay_s"], self.pol["base_delay_s"] * 2 ** (attempt - 1)))
        raise FetchFailed(f"gave up after {self.pol['max_attempts']} attempts ({last})")

    def _wait(self, s: float):
        self.sleeps.append(round(s, 2))
        self.sleep(s)


def _date(hdrs: dict) -> datetime | None:
    try:
        return parsedate_to_datetime(hdrs.get("Date", ""))
    except (TypeError, ValueError):
        return None


def _stale(server: datetime | None, now: datetime, pol: dict) -> bool:
    return server is None or (now - server) > timedelta(minutes=pol["max_server_age_minutes"])


def normalise_hs_property(p: dict, identifiers: list[str]) -> dict:
    """HubSpot v3 property -> the slice 1 property shape that slices 1 and 2 validate against (round-trip tested)."""
    out = {"field_type": p["fieldType"], "label": p["label"], "name": p["name"], "type": p["type"]}
    opts = sorted(p.get("options") or [], key=lambda o: o.get("displayOrder", 0))
    if opts:
        out["options"] = [{"label": o["label"], "value": o["value"]} for o in opts]
    if p["name"] in identifiers:
        out["required"] = True
    if p.get("hasUniqueValue"):
        out["unique"] = True
    return out


def hubspot_properties(base: str, policy: dict, state: dict, now: datetime, sleep=None) -> Result:
    """GET /crm/v3/properties/contacts. state: {last_watermark, last_count, last_properties} from the last accepted read."""
    http = Http(base, policy, sleep)
    r = Result("hubspot_properties", "FETCH_FAILED")
    try:
        _, hdrs, body = http.get("/crm/v3/properties/contacts")
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise FetchFailed("response has no results list")
    except FetchFailed as exc:
        r.detail, r.requests, r.sleeps = str(exc), http.requests, http.sleeps
        return r
    r.requests, r.sleeps, r.passes = http.requests, http.sleeps, 1
    server = _date(hdrs)
    r.server_time = _iso(server) if server else ""
    raw = body["results"]
    bad = [p.get("name", "?") for p in raw if screen(p.get("label", "")) or screen(p.get("description", ""))
           or any(screen(o.get("label", "")) for o in p.get("options") or [])]
    if bad:
        r.verdict, r.detail = "QUARANTINED_METADATA", f"instruction-shaped text in metadata of {len(bad)} property(ies): {', '.join(bad[:3])}"
        return r
    stamps = [parse_dt(p.get("updatedAt")) for p in raw if p.get("updatedAt")]
    newest = max(stamps) if stamps else None
    r.watermark = _iso(newest) if newest else ""
    if server and newest and newest > server + timedelta(minutes=policy["clock_skew_minutes"]):
        r.verdict, r.detail = "FUTURE_TIMESTAMP", f"a property updatedAt {r.watermark} is after the source's own Date {r.server_time}"
        return r
    if _stale(server, now, policy):
        r.verdict, r.detail = "STALE_SERVER_DATE", f"source Date {r.server_time or 'missing'} is older than {policy['max_server_age_minutes']} min"
        return r
    last_n = state.get("last_count") or 0
    if last_n and len(raw) < policy["min_count_ratio"] * last_n:
        r.verdict, r.detail = "TRUNCATED_SUSPECT", f"{len(raw)} properties against {last_n} at the last accepted read"
        return r
    lw = parse_dt(state.get("last_watermark")) if state.get("last_watermark") else None
    if lw and newest and newest < lw:
        r.verdict, r.detail = "STALE_REGRESSION", f"newest updatedAt {r.watermark} is older than the last accepted {state['last_watermark']}"
        return r
    props = [normalise_hs_property(p, policy["identifier_required"]) for p in raw]
    r.data = props
    if state.get("last_properties"):
        from .schema_diff import diff
        r.diff = diff(state["last_properties"], props)
    r.verdict = "OK_SCHEMA_CHANGED" if r.diff else "OK"
    r.detail = f"{len(props)} properties" + (f", {len(r.diff)} change(s) since the last accepted read" if r.diff else "")
    return r


def salesforce_describe(base: str, policy: dict, state: dict, now: datetime, sleep=None) -> Result:
    """GET Contact describe with If-Modified-Since from the cached copy. state: {last_modified, describe}."""
    http = Http(base, policy, sleep)
    r = Result("salesforce_describe", "FETCH_FAILED")
    headers = {}
    if state.get("describe") and state.get("last_modified"):
        headers["If-Modified-Since"] = format_datetime(parse_dt(state["last_modified"]), usegmt=True)
    try:
        status, hdrs, body = http.get("/services/data/v59.0/sobjects/Contact/describe", headers)
    except FetchFailed as exc:
        r.detail, r.requests, r.sleeps = str(exc), http.requests, http.sleeps
        return r
    r.requests, r.sleeps, r.passes = http.requests, http.sleeps, 1
    server = _date(hdrs)
    r.server_time = _iso(server) if server else ""
    if status == 304:
        if not state.get("describe"):
            r.detail = "304 Not Modified but there is no cached describe to reuse"
            return r
        if _stale(server, now, policy):
            r.verdict, r.detail = "STALE_SERVER_DATE", f"source Date {r.server_time or 'missing'} is too old"
            return r
        r.verdict, r.data, r.watermark, r.detail = "OK_NOT_MODIFIED", state["describe"], state["last_modified"], "cached describe still current"
        return r
    try:
        lm = parsedate_to_datetime(hdrs.get("Last-Modified", ""))
    except (TypeError, ValueError):
        lm = None
    r.watermark = _iso(lm) if lm else ""
    if lm and server and lm > server + timedelta(minutes=policy["clock_skew_minutes"]):
        r.verdict, r.detail = "FUTURE_TIMESTAMP", f"Last-Modified {r.watermark} is after the source's Date {r.server_time}"
        return r
    if _stale(server, now, policy):
        r.verdict, r.detail = "STALE_SERVER_DATE", f"source Date {r.server_time or 'missing'} is too old"
        return r
    fields = {f["name"]: f["type"] for f in (body or {}).get("fields", [])}
    missing = [n for n, t in policy["required_sync_fields"].items() if fields.get(n) != t]
    if missing:
        r.verdict, r.detail = "SYNC_FIELD_MISSING", f"opt-out sync depends on {', '.join(missing)}, missing or changed type"
        return r
    if state.get("last_modified") and lm and lm < parse_dt(state["last_modified"]):
        r.verdict, r.detail = "STALE_REGRESSION", f"Last-Modified {r.watermark} is older than the cached {state['last_modified']}"
        return r
    r.verdict, r.data, r.detail = "OK", body, f"{len(fields)} fields"
    return r


PAGED = {
    "hs_memberships": {"ts": "membershipTimestamp", "path": lambda pol: f"/crm/v3/lists/{pol['inclusion_list_id']}/memberships"},
    "hs_contacts": {"ts": "updatedAt", "path": lambda pol: "/crm/v3/objects/contacts?properties=email"},
    "sf_query": {"ts": "SystemModstamp", "path": lambda pol: SOQL_PATH},
}


def paged(kind: str, base: str, policy: dict, state: dict, now: datetime, checkpoint: Path, sleep=None, on_page=None) -> Result:
    """Cursor-paged read (HubSpot paging.next.after, Salesforce nextRecordsUrl) with drift, truncation and resume checks."""
    spec = PAGED[kind]
    http = Http(base, policy, sleep)
    r = Result(kind, "FETCH_FAILED")
    checkpoint = Path(checkpoint)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    for p in range(1, policy["max_passes"] + 1):
        r.passes = p
        cp = json.loads(checkpoint.read_text()) if checkpoint.exists() else None
        records, first_server, nxt, total = [], None, None, None
        if cp and cp.get("kind") == kind:
            records, first_server, nxt, total = cp["records"], parse_dt(cp["first_server"]), cp["next"], cp.get("total")
        page_i = 0
        try:
            while True:
                if nxt is None and records:
                    break
                path = spec["path"](policy)
                if nxt is not None:
                    path = nxt if kind == "sf_query" else path + ("&" if "?" in path else "?") + f"after={quote(str(nxt))}&limit={policy['page_limit']}"
                elif kind != "sf_query":
                    path += ("&" if "?" in path else "?") + f"limit={policy['page_limit']}"
                _, hdrs, body = http.get(path)
                server = _date(hdrs)
                if cp and records and first_server and server and server - first_server > timedelta(minutes=policy["resume_ttl_minutes"]):
                    checkpoint.unlink(missing_ok=True)
                    cp, records, first_server, nxt, total = None, [], None, None, None
                    r.detail = "checkpoint older than resume_ttl by the source clock; restarted from page one"
                    continue
                if first_server is None:
                    first_server = server
                elif cp:
                    r.resumed = True
                if not isinstance(body, dict):
                    raise FetchFailed("page body is not an object")
                chunk = body.get("records") if kind == "sf_query" else body.get("results")
                if not isinstance(chunk, list):
                    raise FetchFailed("page has no records list")
                for rec in chunk:
                    t = parse_dt(rec.get(spec["ts"])) if rec.get(spec["ts"]) else None
                    if t and server and t > server + timedelta(minutes=policy["clock_skew_minutes"]):
                        r.verdict, r.requests, r.sleeps = "FUTURE_TIMESTAMP", http.requests, http.sleeps
                        r.detail = f"a record {spec['ts']} is after the source's own Date"
                        checkpoint.unlink(missing_ok=True)
                        return r
                records += chunk
                total = body.get("totalSize") if kind == "sf_query" else body.get("total")
                nxt = body.get("nextRecordsUrl") if kind == "sf_query" else (body.get("paging") or {}).get("next", {}).get("after")
                page_i += 1
                checkpoint.write_text(json.dumps({"kind": kind, "records": records, "first_server": _iso(first_server) if first_server else "",
                                                  "next": nxt, "total": total}))
                if on_page:
                    on_page(page_i)
                if nxt is None:
                    break
        except FetchFailed as exc:
            r.detail, r.requests, r.sleeps = str(exc), http.requests, http.sleeps
            return r
        r.requests, r.sleeps = http.requests, http.sleeps
        r.server_time = _iso(first_server) if first_server else ""
        drifted = [x for x in records if first_server and x.get(spec["ts"]) and parse_dt(x[spec["ts"]]) > first_server]
        checkpoint.unlink(missing_ok=True)
        if drifted:
            r.verdict, r.detail = "SNAPSHOT_DRIFT", f"{len(drifted)} record(s) changed after page one was served (pass {p})"
            continue
        if _stale(first_server, now, policy):
            r.verdict, r.detail = "STALE_SERVER_DATE", "first page Date is too old"
            return r
        if total is not None and len(records) != total:
            r.verdict, r.detail = "TRUNCATED_SUSPECT", f"read {len(records)} records, source reported {total}"
            return r
        last_n = state.get("last_count") or 0
        if last_n and len(records) < policy["min_count_ratio"] * last_n:
            r.verdict, r.detail = "TRUNCATED_SUSPECT", f"{len(records)} records against {last_n} at the last accepted read"
            return r
        stamps = [parse_dt(x[spec["ts"]]) for x in records if x.get(spec["ts"])]
        r.watermark = _iso(max(stamps)) if stamps else ""
        r.data = records
        r.verdict = "OK_RESUMED" if r.resumed else "OK"
        r.detail = r.detail or f"{len(records)} records in {page_i} page(s)"
        return r
    return r


def accept_into_state(state_path: Path, key: str, res: Result) -> None:
    """Only an accepted result advances the connector state (watermark, count, cached copy)."""
    if not res.accepted:
        return
    st = json.loads(state_path.read_text()) if state_path.exists() else {}
    cur = st.get(key, {})
    if key == "hubspot_properties":
        cur = {"last_watermark": res.watermark or cur.get("last_watermark"), "last_count": len(res.data), "last_properties": res.data,
               "last_fingerprint": sha256_obj(sorted(res.data, key=lambda p: p["name"]))}
    elif key == "salesforce_describe":
        cur = {"last_modified": res.watermark, "describe": res.data}
    else:
        cur = {"last_count": len(res.data or []), "last_watermark": res.watermark}
    st[key] = cur
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st, indent=1, sort_keys=True))


def load_state(state_path: Path) -> dict:
    return json.loads(Path(state_path).read_text()) if Path(state_path).exists() else {}
