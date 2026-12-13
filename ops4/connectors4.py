"""Send-time coverage reads: Salesforce Contact AND Lead, the HubSpot inclusion-segment memberships, HubSpot contacts.

Found while scoping slice 4: slice 3's Salesforce connector (ops3/connectors.py) and F2 slice 3's (rig/connectors.py)
both query `FROM Contact` only, while Salesforce keeps Email Opt Out (HasOptedOutOfEmail) on Lead records too. A person
who exists in Salesforce only as an opted-out lead was invisible to both. Slice 4 reads both objects, and the release
is held unless every read is accepted.

HTTP retries reuse rig.connectors.Http unchanged (vendored): bounded attempts, 429 Retry-After with a cap, 5xx and
malformed JSON back off. Verdicts, checked in this order per page and then per read:
  FETCH_FAILED        still failing after the retry budget
  STALE_SERVER_DATE   the response Date is older than max_server_age_minutes (a cache or replayed export)
  FUTURE_TIMESTAMP    a record timestamp later than the source's own Date plus skew
  SYNC_FIELD_MISSING  (Salesforce) a record lacks Email or HasOptedOutOfEmail
  SNAPSHOT_DRIFT      a record changed after page 1 was served; re-read up to max_passes, then refuse
  TRUNCATED_SUSPECT   fewer rows than the reported total, or under min_count_ratio of the last accepted count
  OK / OK_RESUMED     accepted (OK_RESUMED = finished from a crash checkpoint younger than resume_ttl_minutes)
GET only. State (last accepted counts) and checkpoints live in the run folder.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from rig.connectors import FetchFailed, Http, Result, _date  # noqa: E402  (vendored, unchanged)
from cpo.util import parse_dt  # noqa: E402

ACCEPTED = {"OK", "OK_RESUMED"}
SOQL = {"sf_contact": "SELECT Id, Email, HasOptedOutOfEmail, SystemModstamp FROM Contact ORDER BY SystemModstamp",
        "sf_lead": "SELECT Id, Email, HasOptedOutOfEmail, IsConverted, SystemModstamp FROM Lead ORDER BY SystemModstamp"}
TS = {"sf_contact": "SystemModstamp", "sf_lead": "SystemModstamp", "hs_memberships": "membershipTimestamp", "hs_contacts": "updatedAt"}
READS = ("sf_contact", "sf_lead", "hs_memberships", "hs_contacts")


class SimulatedCrash(Exception):
    pass


def _first_path(kind: str, pol: dict, list_id: str) -> str:
    if kind in SOQL:
        return "/services/data/v59.0/query?q=" + quote(SOQL[kind])
    if kind == "hs_memberships":
        return f"/crm/v3/lists/{list_id}/memberships?limit={pol['page_limit']}"
    return f"/crm/v3/objects/contacts?properties=email,hs_email_optout&limit={pol['page_limit']}"


def read(kind: str, base: str, pol: dict, now: datetime, run_dir, list_id: str = "77", sleep=None, crash_after_page: int | None = None) -> Result:
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    state_p, cp_p = run_dir / "connector_state4.json", run_dir / f"checkpoint_{kind}.json"
    state = json.loads(state_p.read_text()) if state_p.exists() else {}
    http = Http(base, pol, sleep or (lambda s: None))
    r = Result(kind, "FETCH_FAILED")
    sf = kind.startswith("sf_")
    try:
        for p in range(1, pol["max_passes"] + 1):
            r.passes = p
            cp = json.loads(cp_p.read_text()) if cp_p.exists() else None
            recs, first, nxt, total, resumed = [], None, None, None, False
            if cp:
                recs, first, nxt, total = cp["records"], parse_dt(cp["first_server"]), cp["next"], cp["total"]
            drift, page_i = False, 0
            while True:
                if cp and recs and nxt is None:
                    break
                path = _first_path(kind, pol, list_id) if nxt is None else (nxt if sf else _first_path(kind, pol, list_id) + f"&after={quote(str(nxt))}")
                _, hdrs, body = http.get(path)
                server = _date(hdrs)
                if server is None or now - server > timedelta(minutes=pol["max_server_age_minutes"]):
                    cp_p.unlink(missing_ok=True)
                    return _done(r, http, "STALE_SERVER_DATE", f"response Date {server} is older than {pol['max_server_age_minutes']} min", [], server)
                if cp and first and server - first > timedelta(minutes=pol["resume_ttl_minutes"]):
                    cp_p.unlink(missing_ok=True)
                    cp, recs, first, nxt, total = None, [], None, None, None
                    continue
                if cp and recs:
                    resumed = True
                first = first or server
                if not isinstance(body, dict):
                    raise FetchFailed("page body is not an object")
                chunk = body.get("records" if sf else "results")
                if not isinstance(chunk, list):
                    raise FetchFailed("page has no records list")
                for rec in chunk:
                    t = parse_dt(str(rec.get(TS[kind]) or ""))
                    if t and t > server + timedelta(minutes=pol["clock_skew_minutes"]):
                        cp_p.unlink(missing_ok=True)
                        return _done(r, http, "FUTURE_TIMESTAMP", f"a record {TS[kind]} is after the source's own Date", [], server)
                    if sf and any(f not in rec for f in pol["required_sf_fields"]):
                        cp_p.unlink(missing_ok=True)
                        return _done(r, http, "SYNC_FIELD_MISSING", "a Salesforce record lacks " + ", ".join(f for f in pol["required_sf_fields"] if f not in rec), [], server)
                    if t and first and t > first and recs:
                        drift = True
                recs += chunk
                total = body.get("totalSize" if sf else "total")
                nxt = body.get("nextRecordsUrl") if sf else (body.get("paging") or {}).get("next", {}).get("after")
                page_i += 1
                cp_p.write_text(json.dumps({"records": recs, "first_server": first.strftime("%Y-%m-%dT%H:%M:%SZ"), "next": nxt, "total": total}))
                if crash_after_page and page_i == crash_after_page and nxt is not None:
                    raise SimulatedCrash(f"{kind}: process died after page {page_i}")
                if nxt is None:
                    break
            cp_p.unlink(missing_ok=True)
            if drift:
                r.detail = f"drift on pass {p}"
                continue
            if total is not None and len(recs) < int(total):
                return _done(r, http, "TRUNCATED_SUSPECT", f"fetched {len(recs)} of reported total {total}", [], first)
            prior = state.get(kind, {}).get("count")
            if prior and len(recs) < pol["min_count_ratio"] * prior:
                return _done(r, http, "TRUNCATED_SUSPECT", f"{len(recs)} rows vs {prior} last accepted", [], first)
            res = _done(r, http, "OK_RESUMED" if resumed else "OK", f"{len(recs)} rows", recs, first)
            state[kind] = {"count": len(recs), "server_time": res.server_time}
            state_p.write_text(json.dumps(state, indent=1, sort_keys=True))
            return res
        return _done(r, http, "SNAPSHOT_DRIFT", f"records kept changing across {pol['max_passes']} passes", [], None)
    except FetchFailed as exc:
        return _done(r, http, "FETCH_FAILED", str(exc), [], None)


def _done(r: Result, http: Http, verdict: str, detail: str, recs: list, server) -> Result:
    r.verdict, r.detail, r.data = verdict, detail, recs
    r.server_time = server.strftime("%Y-%m-%dT%H:%M:%SZ") if server else ""
    stamps = [x.get(TS.get(r.source, ""), "") for x in recs if isinstance(x, dict)]
    r.watermark = max((s for s in stamps if s), default="")
    r.requests, r.sleeps = http.requests, list(http.sleeps)
    return r


def read_all(base: str, pol: dict, now: datetime, run_dir, list_id: str = "77", sleep=None, crash: dict | None = None) -> dict:
    """All four reads. crash={"hs_memberships": 1} simulates a process death after page 1, then resumes once."""
    out = {}
    for k in READS:
        try:
            out[k] = read(k, base, pol, now, run_dir, list_id, sleep, crash_after_page=(crash or {}).get(k))
        except SimulatedCrash:
            out[k] = read(k, base, pol, now, run_dir, list_id, sleep)
    return out


def accepted(reads: dict) -> bool:
    return all(r.verdict in ACCEPTED for r in reads.values())
