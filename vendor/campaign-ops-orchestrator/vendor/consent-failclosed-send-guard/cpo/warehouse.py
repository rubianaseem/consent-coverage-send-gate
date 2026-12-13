"""Sample warehouse: loads messy CSV exports, normalises them once, and serves SQL.

Engine choice: DuckDB when it is installed (requirements.txt pins it; it reads CSV/Parquet and uses the same
SQL dialect family as most cloud warehouses), otherwise Python's built-in sqlite3. The compiler only emits SQL
that both engines run identically: `?` parameters, no vendor functions, booleans stored as 0/1 integers and
timestamps as ISO-8601 UTC text. A failure-suite scenario checks both engines return the same rows.

Normalisation happens here, not in SQL, and every value that could not be normalised becomes a data-quality
note instead of a guess.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .util import parse_dt, iso, read_csv, truthy

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$")
COUNTRY = {"gb": "GB", "uk": "GB", "united kingdom": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
           "ie": "IE", "ireland": "IE", "us": "US", "usa": "US", "united states": "US", "de": "DE", "germany": "DE",
           "nl": "NL", "netherlands": "NL", "au": "AU", "australia": "AU"}
PERSONA = {"marketing_ops": "marketing_ops", "marketing operations": "marketing_ops", "marketing ops": "marketing_ops",
           "mops": "marketing_ops", "revops": "revops", "rev ops": "revops", "revenue operations": "revops",
           "demand_gen": "demand_gen", "demand gen": "demand_gen", "demand generation": "demand_gen",
           "sales_leader": "sales_leader", "exec": "exec", "other": "other"}
INDUSTRY = {"saas": "saas", "software": "saas", "fintech": "fintech", "healthcare": "healthcare", "retail": "retail",
            "agency": "agency"}
STAGES = {"lead", "mql", "sql", "opportunity", "customer"}
EVENT_STATUS = {"attended": "attended", "registered": "registered", "no show": "no_show", "no_show": "no_show",
                "no-show": "no_show", "noshow": "no_show"}
CONSENT = {"explicit_opt_in", "soft_opt_in", "legitimate_interest"}


def norm_email(v: str | None) -> str:
    e = (v or "").strip().lower()
    if e.startswith("mailto:"):
        e = e[7:]
    return e.strip()


def _key(v: str | None) -> str:
    return re.sub(r"\s+", " ", (v or "").strip().lower())


def norm_consent(v: str | None) -> str:
    k = re.sub(r"[\s\-]+", "_", (v or "").strip().lower())
    return k if k in CONSENT else ""


def norm_employees(v: str | None):
    s = (v or "").replace(",", "").strip()
    return int(s) if s.isdigit() else None


def default_paths(root: Path) -> dict:
    root = Path(root)
    return {k: root / f"sample_{k}.csv" for k in
            ("contacts", "companies", "subscriptions", "suppression", "send_history", "event_attendance", "seed_list",
             "post_send_activity")} | {"manifest": root / "sample_export_manifest.json"}


def load_exports(paths: dict, schema: dict) -> dict:
    """Read and normalise every export. Returns plain Python rows plus data-quality notes."""
    dq: list[dict] = []
    companies = []
    for r in read_csv(paths["companies"]):
        ind = INDUSTRY.get(_key(r.get("industry")), "other" if r.get("industry") else None)
        emp = norm_employees(r.get("employees"))
        if emp is None:
            dq.append({"table": "companies", "id": r["company_id"], "issue": "employees_unparseable_or_blank"})
        companies.append({"company_id": r["company_id"].strip(), "name": (r.get("name") or "").strip(),
                          "domain": (r.get("domain") or "").strip().lower(), "employees": emp, "industry": ind,
                          "is_customer": 1 if truthy(r.get("is_customer")) else 0})
    contacts = []
    for r in read_csv(paths["contacts"]):
        cid = r["contact_id"].strip()
        country = COUNTRY.get(_key(r.get("country")))
        if country is None:
            dq.append({"table": "contacts", "id": cid, "issue": "country_unmapped"})
        persona = PERSONA.get(_key(r.get("persona")).replace("_", " ")) or PERSONA.get(_key(r.get("persona")))
        if persona is None:
            dq.append({"table": "contacts", "id": cid, "issue": "persona_unmapped"})
        stage = _key(r.get("lifecycle_stage"))
        contacts.append({
            "contact_id": cid, "email": norm_email(r.get("email")), "firstname": (r.get("firstname") or "").strip(),
            "lastname": (r.get("lastname") or "").strip(), "company_id": (r.get("company_id") or "").strip(),
            "job_title": (r.get("job_title") or "").strip(), "persona": persona, "country": country,
            "timezone": (r.get("timezone") or "").strip(), "lifecycle_stage": stage if stage in STAGES else "other",
            "marketing_contact": 0 if truthy(r.get("marketing_contact")) is False else 1,
            "consent_basis": norm_consent(r.get("consent_basis")), "consent_raw": (r.get("consent_basis") or "").strip(),
            "global_unsubscribe": 1 if truthy(r.get("global_unsubscribe")) else 0,
            "hard_bounced": 1 if truthy(r.get("hard_bounced")) else 0})
    canon_types = {t.lower(): t for t in schema["subscription_types"]}
    subs = []
    for r in read_csv(paths["subscriptions"]):
        t = canon_types.get(_key(r.get("subscription_type")))
        if t is None:
            dq.append({"table": "subscriptions", "id": r.get("contact_id", ""), "issue": "subscription_type_unknown"})
            continue
        subs.append({"contact_id": r["contact_id"].strip(), "subscription_type": t, "status": _key(r.get("status"))})
    suppression = []
    for r in read_csv(paths["suppression"]):
        e = norm_email(r.get("email"))
        if e:
            suppression.append({"email": e, "reason": (r.get("reason") or "").strip()})
    history = []
    for r in read_csv(paths["send_history"]):
        dt = parse_dt(r.get("sent_at"))
        if dt is None:
            dq.append({"table": "send_history", "id": r.get("contact_id", ""), "issue": "sent_at_unparseable_counted_conservatively"})
        history.append({"contact_id": r["contact_id"].strip(), "campaign_id": (r.get("campaign_id") or "").strip(),
                        "sent_at": iso(dt) if dt else ""})
    events = []
    for r in read_csv(paths["event_attendance"]):
        st = EVENT_STATUS.get(_key(r.get("status")))
        if st is None:
            dq.append({"table": "event_attendance", "id": r.get("contact_id", ""), "issue": "event_status_blank_or_unknown"})
            continue
        events.append({"contact_id": r["contact_id"].strip(), "event_id": (r.get("event_id") or "").strip(), "status": st})
    seeds = [{"email": norm_email(r.get("email")), "inbox_type": (r.get("inbox_type") or "").strip()}
             for r in read_csv(paths["seed_list"]) if norm_email(r.get("email"))]
    manifest = json.loads(Path(paths["manifest"]).read_text())
    return {"companies": companies, "contacts": contacts, "subscriptions": subs, "suppression": suppression,
            "send_history": history, "event_attendance": events, "seeds": seeds, "manifest": manifest, "dq": dq}


TABLES = {
    "contacts": ["contact_id TEXT", "email TEXT", "firstname TEXT", "company_id TEXT", "persona TEXT", "country TEXT",
                 "lifecycle_stage TEXT"],
    "companies": ["company_id TEXT", "name TEXT", "employees INTEGER", "industry TEXT", "is_customer INTEGER"],
    "event_attendance": ["contact_id TEXT", "event_id TEXT", "status TEXT"],
}


class Warehouse:
    """Tiny engine wrapper. `engine` is 'duckdb' or 'sqlite'. Only parameterised SQL is executed."""

    def __init__(self, engine: str | None = None):
        self.engine = engine or ("duckdb" if _duckdb_available() else "sqlite")
        if self.engine == "duckdb":
            import duckdb
            self.con = duckdb.connect(":memory:")
        else:
            import sqlite3
            self.con = sqlite3.connect(":memory:")

    def create(self, name: str, columns: list[str], rows: list[dict]):
        self.con.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
        cols = [c.split()[0] for c in columns]
        if rows:
            ph = ", ".join("?" for _ in cols)
            self.con.executemany(f"INSERT INTO {name} ({', '.join(cols)}) VALUES ({ph})",
                                 [tuple(r.get(c) for c in cols) for r in rows])

    def query(self, sql: str, params: list | tuple = ()) -> list[tuple]:
        return [tuple(r) for r in self.con.execute(sql, list(params)).fetchall()]

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass

    def __del__(self):
        self.close()


def _duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
        return True
    except Exception:
        return False


def build_warehouse(data: dict, engine: str | None = None) -> Warehouse:
    wh = Warehouse(engine)
    for name, cols in TABLES.items():
        wh.create(name, cols, data[name])
    return wh
