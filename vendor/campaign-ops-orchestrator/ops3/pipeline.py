"""End-to-end slice 3 flow, all local. Steps are separate functions so the CLI, the demo and the tests share them.

  sync_all           mock HubSpot / Salesforce / ESP -> checked snapshots -> slice 2-shaped exports + a manifest built
                     from each source's own clock (missing entry when a snapshot is not accepted)
  run_slice2         slice 2 (vendored, which runs slice 1 inside) on those exports
  hold_queue         slice 2's unknown-value queue + cross-system evidence
  Nothing here writes to any CRM or ESP, sends, or deletes.
"""
from __future__ import annotations

import csv
import json
import shutil
from datetime import datetime
from pathlib import Path

from . import ROOT, VENDOR, fixtures, connectors
from cpo.util import canonical_json, read_csv, sha256_file, write_csv  # noqa: E402
from fcg import pipeline as s2  # noqa: E402
from fcg.guard import evaluate  # noqa: E402
from fcg.proposals import build_queue  # noqa: E402
from fcg.values import load_registry  # noqa: E402

SERVER_TIME = "2026-12-01T08:55:00Z"
HS_TS = {"contacts": "updated_at", "subscriptions": "updated_at", "suppression": "added_at"}
CONTACT_FIELDS = ["contact_id", "email", "firstname", "lastname", "company_id", "job_title", "persona", "country", "timezone",
                  "lifecycle_stage", "marketing_contact", "consent_basis", "global_unsubscribe", "hard_bounced", "updated_at"]


def _iso(s: str, fallback="2026-11-01T00:00:00Z") -> str:
    s = (s or "").strip()
    if not s:
        return fallback
    return s if "T" in s else s + "T00:00:00Z"


def build_fixtures(root: Path = ROOT, server_time: str = SERVER_TIME, params: dict | None = None) -> dict[str, fixtures.FixtureServer]:
    """Mock servers over the sample files. params may override per source, e.g. {"esp": {"faults": ["429:1"]}}."""
    params = params or {}
    base = {"server_time": server_time, "page_size": 7}
    hs = {}
    for coll, tsf in HS_TS.items():
        rows = read_csv(root / f"sample_{coll}.csv")
        hs[coll] = [{"id": r.get("contact_id") or f"{coll}-{i}", "props": dict(r), "ts": _iso(r.get(tsf))} for i, r in enumerate(rows)]
    sf = [{"id": f"003{i:04d}", "props": {"Email": r["email"], "HasOptedOutOfEmail": r["email_opt_out"]}, "ts": _iso(r["updated_at"])}
          for i, r in enumerate(read_csv(root / "sample_salesforce_optout.csv"))]
    esp = [{"id": f"e{i}", "props": {"email": r["email"], "type": r["event_type"]}, "ts": _iso(r["event_time"])}
           for i, r in enumerate(read_csv(root / "sample_esp_events.csv"))]
    return {"hubspot": fixtures.FixtureServer("hubspot", hs, {**base, **params.get("hubspot", {})}),
            "salesforce": fixtures.FixtureServer("salesforce", {"query": sf}, {**base, **params.get("salesforce", {})}),
            "esp": fixtures.FixtureServer("esp", {"events": esp}, {**base, **params.get("esp", {})})}


def sync_all(out_dir, policy: dict, registry: dict, root: Path = ROOT, params: dict | None = None, sleep=None, checkpoint=False) -> dict:
    """Returns {"ok": bool, "evidence": [...], "manifest": {...}, "dir": path}. Files are written only for accepted snapshots."""
    out = Path(out_dir)
    syn = out / "synced"
    syn.mkdir(parents=True, exist_ok=True)
    state = out / "connector_state.json"
    servers = build_fixtures(root, params=params)
    evidence, results = [], {}
    for s in servers.values():
        s.__enter__()
    try:
        for source, coll in (("hubspot", "contacts"), ("hubspot", "subscriptions"), ("hubspot", "suppression"), ("salesforce", "query"), ("esp", "events")):
            c = connectors.Connector(source, servers[source].base_url, policy, state, sleep=sleep or (lambda x: None),
                                     checkpoint_dir=(out / "checkpoints") if checkpoint else None)
            r = c.fetch(coll)
            results[(source, coll)] = r
            evidence.append(r.evidence() | {"sleeps": r.sleeps})
    finally:
        for s in servers.values():
            s.__exit__()
    ok = all(r.verdict == "OK" for r in results.values())
    manifest = {}
    if all(results[("hubspot", c)].verdict == "OK" for c in HS_TS):
        manifest["crm"] = min(results[("hubspot", c)].server_time for c in HS_TS)
    if results[("salesforce", "query")].verdict == "OK":
        manifest["salesforce"] = results[("salesforce", "query")].server_time
    if results[("esp", "events")].verdict == "OK":
        manifest["esp"] = results[("esp", "events")].server_time
    if ok:
        note = "# SYNTHETIC DATA re-materialised from the mock connector; same columns as the slice 2 exports."
        def hs_rows(coll, fields):
            return [{f: r.get(f, "") for f in fields} for r in results[("hubspot", coll)].records]
        write_csv(syn / "contacts.csv", hs_rows("contacts", CONTACT_FIELDS), CONTACT_FIELDS)
        write_csv(syn / "subscriptions.csv", hs_rows("subscriptions", ["contact_id", "subscription_type", "status", "updated_at"]),
                  ["contact_id", "subscription_type", "status", "updated_at"])
        write_csv(syn / "suppression.csv", hs_rows("suppression", ["email", "reason", "added_at"]), ["email", "reason", "added_at"])
        write_csv(syn / "salesforce_optout.csv", [{"email": r["Email"], "email_opt_out": r["HasOptedOutOfEmail"], "updated_at": r["SystemModstamp"]}
                                                  for r in results[("salesforce", "query")].records], ["email", "email_opt_out", "updated_at"])
        write_csv(syn / "esp_status.csv", connectors.esp_latest_status(results[("esp", "events")].records, registry), ["email", "status", "updated_at"])
    (syn / "sync_manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    (out / "sync_evidence.json").write_text(json.dumps({"snapshots": evidence, "manifest": manifest}, indent=1, sort_keys=True) + "\n")
    return {"ok": ok, "evidence": evidence, "manifest": manifest, "dir": str(syn)}


def slice2_inputs(syn: Path, root: Path = ROOT) -> dict:
    d = {k: root / f"sample_{k}.csv" for k in ("companies", "send_history", "event_attendance", "seed_list")}
    d.update({"contacts": syn / "contacts.csv", "subscriptions": syn / "subscriptions.csv", "suppression": syn / "suppression.csv",
              "manifest": root / "sample_export_manifest.json", "esp": syn / "esp_status.csv", "salesforce": syn / "salesforce_optout.csv",
              "sync": syn / "sync_manifest.json"})
    return d


def run_slice2(brief: Path, inputs: dict, out_dir, as_of: str, cfg_dir=None) -> dict:
    return s2.run(brief, inputs, out_dir, as_of, client=None, cfg_dir=cfg_dir or (VENDOR / "config"))


def hold_queue(inputs: dict, brief: dict, as_of: str, registry: dict) -> dict:
    from cpo.util import parse_dt
    world = s2.load_world(inputs)
    sources = json.loads((VENDOR / "config" / "sources.json").read_text())
    g = evaluate(world, brief.get("subscription_type", ""), parse_dt(as_of), registry, sources)
    queue = build_queue(g["unknown_values"], registry)
    return {"world": world, "guard": g, "queue": queue}


def config_with_registry(registry: dict, dest) -> Path:
    """A copy of slice 2's config dir whose flag_values.json is the approved registry. vendor/ is never modified."""
    dest = Path(dest)
    if dest.exists():
        raise RuntimeError(f"{dest} exists; use a fresh run folder")
    shutil.copytree(VENDOR / "config", dest)
    (dest / "flag_values.json").write_text(json.dumps(registry, indent=1, ensure_ascii=True, sort_keys=True) + "\n")
    return dest
