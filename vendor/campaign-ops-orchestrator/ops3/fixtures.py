"""Local fixture servers that imitate the READ side of HubSpot, Salesforce and an ESP. Mock only: no credentials,
no network beyond 127.0.0.1, no write endpoints (any non-GET request gets 405).

Shapes are simplified from public API documentation as I understand it, not verified against live accounts:
  hubspot     GET /crm/v3/objects/<collection>?limit=&after=   -> results[].properties, paging.next.after
  salesforce  GET /services/data/v59.0/query?q=...             -> totalSize, records[], nextRecordsUrl
  esp         GET /v3/events?cursor=&limit=                    -> events[], next_cursor, total
Every response carries an HTTP Date header taken from the fixture's own clock (params.server_time).

Fault injection (params.faults): ["429:2", "500:1"] makes the first N requests return those codes in order.
429 responses carry Retry-After (params.retry_after list, default 1). params.drift = "once" | "always" makes a record
change after the first page was served (its timestamp is later than the first page's Date). params.future_record puts
one record in the future. params.truncate makes the reported total larger than what is served.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

FMT = "%Y-%m-%dT%H:%M:%SZ"


def _dt(s: str) -> datetime:
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


def synth_records(source: str, p: dict) -> dict[str, list[dict]]:
    """Generic records for eval scenarios: record i has timestamp max_ts - i minutes."""
    mx = _dt(p["max_ts"])
    out = []
    for i in range(p["n"]):
        ts = (mx - timedelta(minutes=i)).strftime(FMT)
        out.append({"email": f"person{i:02d}@scenario.example", "status": "subscribed", "ts": ts})
    if p.get("future_record") and out:
        out[-1]["ts"] = (_dt(p["server_time"]) + timedelta(hours=2)).strftime(FMT)
    return {"contacts": out, "events": out, "query": out}


class FixtureServer:
    """collections: name -> list of {"id": str, "props": {...}, "ts": ISO}. Use as a context manager."""

    def __init__(self, source: str, collections: dict[str, list[dict]], params: dict):
        self.source, self.collections, self.p = source, collections, dict(params)
        self.faults: list[str] = []
        for f in self.p.get("faults", []):
            code, n = f.split(":")
            self.faults += [code] * int(n)
        self.requests = 0
        self.pass_no = 0
        self.log: list[str] = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer._get(self)

            def _no(self):
                self.send_response(405)
                self.end_headers()

            do_POST = do_PUT = do_PATCH = do_DELETE = _no

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- request handling
    def _send(self, h, code: int, body: dict | None, date: datetime, extra: dict | None = None):
        raw = json.dumps(body or {}).encode()
        h.send_response_only(code)  # no automatic Date header: the fixture clock is the only one
        h.send_header("Content-Type", "application/json")
        h.send_header("Date", format_datetime(date, usegmt=True))
        for k, v in (extra or {}).items():
            h.send_header(k, str(v))
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)

    def _get(self, h):
        u = urlparse(h.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        base = _dt(self.p["server_time"])
        with self.lock:
            self.requests += 1
            self.log.append(h.path)
            if self.faults:
                code = int(self.faults.pop(0))
                extra = {}
                if code == 429:
                    ra = self.p.get("retry_after") or [1]
                    extra["Retry-After"] = ra[min(self.requests - 1, len(ra) - 1)]
                return self._send(h, code, {"error": "fault injected"}, base, extra)
            first_page = not (q.get("after") or q.get("cursor") or "/query/" in u.path)
            if first_page:
                self.pass_no += 1
        cursor = int(q.get("after") or q.get("cursor") or (u.path.rsplit("-", 1)[1] if "/query/" in u.path else 0) or 0)
        coll = self._collection(u.path)
        if coll is None:
            return self._send(h, 404, {"error": "unknown path"}, base)
        recs = [dict(r) for r in self.collections[coll]]
        limit = int(self.p.get("page_size", 5))  # the server caps page size, as real APIs do
        page_index = cursor // max(limit, 1)
        date = base
        drift = self.p.get("drift")
        if drift and (drift == "always" or self.pass_no == 1):
            date = base + timedelta(seconds=60 * page_index)
            if page_index >= 1 and recs[cursor:cursor + limit]:
                recs[cursor]["ts"] = (date - timedelta(seconds=10)).strftime(FMT)
        page = recs[cursor:cursor + limit]
        nxt = cursor + limit if cursor + limit < len(recs) else None
        total = len(recs) if not self.p.get("truncate") else self.p.get("prior_count", len(recs))
        if self.source == "hubspot":
            body = {"results": [{"id": r["id"], "properties": {**r["props"], "lastmodifieddate": r["ts"],
                                                                "hs_lastmodifieddate": r["ts"]}} for r in page]}
            if nxt is not None:
                body["paging"] = {"next": {"after": str(nxt)}}
        elif self.source == "salesforce":
            body = {"totalSize": total, "done": nxt is None,
                    "records": [{"Id": r["id"], **r["props"], "SystemModstamp": r["ts"]} for r in page]}
            if nxt is not None:
                body["nextRecordsUrl"] = f"/services/data/v59.0/query/01gFIXTURE-{nxt}"
        else:
            body = {"total": total, "events": [{**r["props"], "event_time": r["ts"]} for r in page]}
            body["next_cursor"] = str(nxt) if nxt is not None else None
        self._send(h, 200, body, date)

    def _collection(self, path: str) -> str | None:
        if self.source == "hubspot" and path.startswith("/crm/v3/objects/"):
            c = path.rsplit("/", 1)[1]
            return c if c in self.collections else None
        if self.source == "salesforce" and path.startswith("/services/data/v59.0/query"):
            return "query"
        if self.source == "esp" and path == "/v3/events":
            return "events"
        return None


def scenario_server(source: str, p: dict) -> FixtureServer:
    """Fixture server for an eval scenario (records come from synth_records)."""
    recs = synth_records(source, p)
    name = {"hubspot": "contacts", "salesforce": "query", "esp": "events"}[source]
    coll = [{"id": f"r{i}", "props": ({"email": r["email"], "status": r["status"]} if source != "esp" else
                                       {"email": r["email"], "type": r["status"]}), "ts": r["ts"]}
            for i, r in enumerate(recs[name])]
    return FixtureServer(source, {name: coll}, p)
