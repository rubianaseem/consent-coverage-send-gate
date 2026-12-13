"""Local fixture servers for the four send-time coverage reads (127.0.0.1, GET only). SYNTHETIC DATA.

  GET /services/data/v59.0/query?q=SELECT ... FROM Contact|Lead     Salesforce SOQL, paged via nextRecordsUrl
  GET /crm/v3/lists/{id}/memberships?after=&limit=                  HubSpot list memberships (inclusion segment)
  GET /crm/v3/objects/contacts?properties=email,hs_email_optout     HubSpot contacts with the opt-out property
Each response carries the source's own Date header (the scenario clock, which advances one second per request).
Faults per read (key = sf_contact | sf_lead | hs_memberships | hs_contacts):
  429xN / 500xN / 503xN    N failures first      retry_after_600   429 with a 600 s Retry-After
  truncated                reported total > rows  future            one record later than the Date header
  missing_field            HasOptedOutOfEmail dropped (Salesforce)  stale_date   Date header two hours old
  drift_once/drift_forever a record changes after page 1 (first pass only / every pass)
  bad_json_xN              N malformed bodies     unavailable       always 503
Any other method gets 405: nothing here can be written.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

FMT = "%Y-%m-%dT%H:%M:%SZ"


def _dt(s: str) -> datetime:
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


class World:
    def __init__(self, now: str, sf_contacts: list, sf_leads: list, memberships: list, hs_contacts: list, faults: dict | None = None,
                 list_id: str = "77", page_size: int = 2):
        self.t = _dt(now)
        self.data = {"sf_contact": sf_contacts, "sf_lead": sf_leads, "hs_memberships": memberships, "hs_contacts": hs_contacts}
        self.faults = dict(faults or {})
        self.counters: dict[str, int] = {}
        self.passes: dict[str, int] = {}
        self.list_id, self.page = list_id, page_size
        self.methods_refused = 0
        self.lock = threading.Lock()

    def tick(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


TS = {"sf_contact": "SystemModstamp", "sf_lead": "SystemModstamp", "hs_memberships": "membershipTimestamp", "hs_contacts": "updatedAt"}


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def date_time_string(self, timestamp=None):  # the source's clock, never the host clock
        return format_datetime(getattr(self, "_date", None) or self.server.world.t, usegmt=True)

    def _send(self, code, body=None, date=None, extra=None, raw=None):
        w: World = self.server.world
        self._date = date or w.t
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _no(self):
        self.server.world.methods_refused += 1
        self._send(405, {"error": "read-only fixture"})

    do_POST = do_PUT = do_PATCH = do_DELETE = _no

    def do_GET(self):
        w: World = self.server.world
        with w.lock:
            now = w.tick()
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path.startswith("/services/data/v59.0/query"):
                if u.path.rstrip("/").endswith("query"):
                    soql = unquote(q.get("q", [""])[0])
                    kind = "sf_lead" if re.search(r"\bFROM\s+Lead\b", soql, re.I) else "sf_contact"
                    offset = 0
                else:
                    tail = u.path.rsplit("/", 1)[-1]
                    kind, offset = ("sf_lead" if tail.startswith("lead") else "sf_contact"), int(tail.split("-")[1])
            elif re.fullmatch(rf"/crm/v3/lists/{w.list_id}/memberships", u.path):
                kind, offset = "hs_memberships", int(q.get("after", ["0"])[0] or 0)
            elif u.path == "/crm/v3/objects/contacts":
                kind, offset = "hs_contacts", int(q.get("after", ["0"])[0] or 0)
            else:
                return self._send(404, {"error": "unknown path"})
            n = w.counters[kind] = w.counters.get(kind, 0) + 1
            f = w.faults.get(kind, "")
            m = re.fullmatch(r"(429|500|503|bad_json)x(\d+)", f)
            if m and n <= int(m.group(2)):
                if m.group(1) == "bad_json":
                    return self._send(200, raw=b"{not json")
                return self._send(int(m.group(1)), {"error": "fault"}, extra={"Retry-After": "1"} if m.group(1) == "429" else None)
            if f == "retry_after_600":
                return self._send(429, {"error": "slow down"}, extra={"Retry-After": "600"})
            if f == "unavailable":
                return self._send(503, {"error": "down"})
            date = now - timedelta(hours=2) if f == "stale_date" else now
            if offset == 0:
                w.passes[kind] = w.passes.get(kind, 0) + 1
            rows = [dict(r) for r in w.data[kind]]
            ts = TS[kind]
            if f == "future" and rows:
                rows[0][ts] = (now + timedelta(hours=3)).strftime(FMT)
            if f == "missing_field":
                for r in rows:
                    r.pop("HasOptedOutOfEmail", None)
            drifting = f == "drift_forever" or (f == "drift_once" and w.passes.get(kind, 0) == 1)
            if drifting and offset > 0 and rows:
                rows[offset][ts] = now.strftime(FMT)  # a record on this page changed after page 1 was served
            total = len(rows) + (3 if f == "truncated" else 0)
            page = rows[offset:offset + w.page]
            nxt = offset + w.page if offset + w.page < len(rows) else None
            if kind.startswith("sf_"):
                body = {"totalSize": total, "done": nxt is None, "records": page}
                if nxt is not None:
                    body["nextRecordsUrl"] = f"/services/data/v59.0/query/{'lead' if kind == 'sf_lead' else 'contact'}-{nxt}"
            else:
                body = {"total": total, "results": page}
                if nxt is not None:
                    body["paging"] = {"next": {"after": str(nxt)}}
            return self._send(200, body, date=date)


class Server:
    def __init__(self, world: World):
        self.world = world
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.httpd.world = world
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()


def records_from_case(contacts: list[dict], at: str, list_id: str = "77") -> dict:
    """Turns a cases_v2 coverage world (or the sample CSV world) into what each API would return at T0 or T1."""
    sf_c, sf_l, mem, hs = [], [], [], []
    for c in contacts:
        if c.get("joins_after_t0") and at == "t0":
            continue
        sf = [dict(r) for r in c["sf"]]
        if at == "t1":
            for ch in c.get("t1_changes", []):
                sf[ch["index"]].update(HasOptedOutOfEmail=ch["HasOptedOutOfEmail"], SystemModstamp=ch["SystemModstamp"])
        for r in sf:
            rec = {"attributes": {"type": r["object"]}, "Id": r["Id"], "Email": r["Email"], "HasOptedOutOfEmail": r["HasOptedOutOfEmail"],
                   "SystemModstamp": r["SystemModstamp"]}
            if r["object"] == "Lead":
                rec["IsConverted"] = r.get("IsConverted", False)
                sf_l.append(rec)
            else:
                sf_c.append(rec)
        h = c["hs"]
        if c.get("in_segment"):
            mem.append({"recordId": h["hs_id"], "membershipTimestamp": "2026-11-15T10:00:00Z"})
        hs.append({"id": h["hs_id"], "properties": {"email": h["email"], "hs_email_optout": "true" if str(h.get("global_unsubscribe", "")).strip().lower() in ("yes", "true") else ""},
                   "updatedAt": h["updated_at"]})
    return {"sf_contact": sf_c, "sf_lead": sf_l, "hs_memberships": mem, "hs_contacts": hs}
