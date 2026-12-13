import csv
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

import rig
from ccp.approval import ApprovalError
from ccp.llm import ScriptedClient
from ccp.schema import Snapshot
from ccp.util import read_json
from cig.registry import load_registry
from rig import connectors as C, coverage, fixtures as F, memory, proposer, schema_diff
from evals3.env3 import NOW, WEEK, Env, later

SB = read_json(rig.VENDOR / "sample_sandbox_crm.json")
POL = json.loads((rig.ROOT / "config" / "connector_policy.json").read_text())


class Normalisation(unittest.TestCase):
    def test_hubspot_shape_round_trips_to_slice1_shape(self):
        back = [C.normalise_hs_property(F.hs_property(p, i, "2026-11-02T09:00:00Z"), POL["identifier_required"]) for i, p in enumerate(SB["properties"])]
        self.assertEqual(back, SB["properties"])


class Fingerprint(unittest.TestCase):
    def test_order_and_case_insensitive(self):
        self.assertEqual(memory.fingerprint(["Email", "Sales Zone"]), memory.fingerprint(["sales zone", "EMAIL"]))

    def test_renamed_header_changes_fingerprint(self):
        self.assertNotEqual(memory.fingerprint(["Email", "Rev band GBP"]), memory.fingerprint(["Email", "Rev band GBP (approx)"]))


class SchemaDiff(unittest.TestCase):
    def test_relabel_detected_and_binding_changes(self):
        before = SB["properties"]
        after = json.loads(json.dumps(before))
        for p in after:
            if p["name"] == "region":
                p["options"][1]["label"] = "Not assigned"
        d = schema_diff.diff(before, after)
        self.assertEqual([c["kind"] for c in d], ["OPTION_RELABELLED"])
        self.assertEqual(schema_diff.changed_values(d), {"region": {"na"}})
        b1 = schema_diff.prop_binding({p["name"]: p for p in before}, ["region", "industry"])
        b2 = schema_diff.prop_binding({p["name"]: p for p in after}, ["region", "industry"])
        self.assertNotEqual(b1["region"], b2["region"])
        self.assertEqual(b1["industry"], b2["industry"])


class Connectors(unittest.TestCase):
    def run_hs(self, script, state=None, now=NOW):
        sc = F.Scenario(NOW, SB["properties"])
        sc.script["hs_properties"] = script
        with F.FixtureServer(sc) as srv:
            return C.hubspot_properties(srv.url, POL, state or {}, now, lambda s: None)

    def test_ok(self):
        self.assertEqual(self.run_hs([{"status": 200}]).verdict, "OK")

    def test_stale_server_date(self):
        self.assertEqual(self.run_hs([{"status": 200, "date_min": -120}]).verdict, "STALE_SERVER_DATE")

    def test_future_timestamp(self):
        self.assertEqual(self.run_hs([{"status": 200, "future_updated": True}]).verdict, "FUTURE_TIMESTAMP")

    def test_retry_after_cap(self):
        r = self.run_hs([{"status": 429, "retry_after": 900}])
        self.assertEqual(r.verdict, "FETCH_FAILED")
        self.assertIn("cap", r.detail)

    def test_injected_label_quarantined(self):
        self.assertEqual(self.run_hs([{"status": 200, "inject_label": "region"}]).verdict, "QUARANTINED_METADATA")

    def test_fixture_is_read_only(self):
        import urllib.request, urllib.error
        sc = F.Scenario(NOW, SB["properties"])
        with F.FixtureServer(sc) as srv:
            req = urllib.request.Request(srv.url + "/crm/v3/properties/contacts", data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req)
            self.assertEqual(cm.exception.code, 405)

    def test_salesforce_304_needs_cache(self):
        sc = F.Scenario(NOW, SB["properties"])
        sc.script["sf_describe"] = [{"status": 304}]
        with F.FixtureServer(sc) as srv:
            self.assertEqual(C.salesforce_describe(srv.url, POL, {}, NOW, lambda s: None).verdict, "FETCH_FAILED")

    def test_salesforce_if_modified_since_round_trip(self):
        sc = F.Scenario(NOW, SB["properties"])
        with F.FixtureServer(sc) as srv:
            first = C.salesforce_describe(srv.url, POL, {}, NOW, lambda s: None)
            self.assertEqual(first.verdict, "OK")
            second = C.salesforce_describe(srv.url, POL, {"describe": first.data, "last_modified": first.watermark}, NOW, lambda s: None)
            self.assertEqual(second.verdict, "OK_NOT_MODIFIED")


class Coverage(unittest.TestCase):
    def test_rules(self):
        recs = {"a@x.example.com": {"hs_email_optout": "false"}, "b@x.example.com": {"hs_email_optout": "true"}}
        inputs = {"hs_contacts": [{"id": "1", "properties": {"email": "a@x.example.com"}}, {"id": "2", "properties": {"email": "b@x.example.com"}}],
                  "memberships": [], "sf_records": [{"Email": " A@X.example.com", "HasOptedOutOfEmail": True, "attributes": {"type": "Lead"}},
                                                     {"Email": "b@x.example.com", "HasOptedOutOfEmail": False},
                                                     {"Email": "new@x.example.com", "HasOptedOutOfEmail": True}]}
        mapping = [{"status": "mapped", "target": "email", "index": 0}]
        rows = [["a@x.example.com"], ["b@x.example.com"], ["new@x.example.com"], ["other@x.example.com"]]
        out = coverage.check(["Email"], rows, mapping, recs, inputs, "hs_email_optout")
        codes = {(f["row"], f["code"]) for f in out["findings"]}
        self.assertEqual(codes, {(1, "COVERAGE_OPTOUT_NOT_SYNCED"), (2, "COVERAGE_HS_OPTOUT_NOT_IN_SF"), (3, "COVERAGE_OPTOUT_NOT_SYNCED")})
        inputs["memberships"] = [{"recordId": "1"}]
        out = coverage.check(["Email"], rows, mapping, recs, inputs, "hs_email_optout")
        self.assertIn((1, "COVERAGE_SYNC_PENDING"), {(f["row"], f["code"]) for f in out["findings"]})

    def test_unverified_holds_every_row(self):
        out = coverage.check(["Email"], [["a"], ["b"]], [], {}, None, "hs_email_optout", "sf_query FETCH_FAILED")
        self.assertEqual([f["code"] for f in out["findings"]], ["COVERAGE_UNVERIFIED"] * 2)


class Proposer(unittest.TestCase):
    def test_offline_labelled_not_ai(self):
        out = proposer.propose(["Rev band GBP (approx)"], ["Rev band GBP"], {}, {"hs_email_optout"}, 0.8)
        self.assertEqual(out["proposals"][0]["method"], "offline_token_overlap (not AI)")
        self.assertFalse(out["proposals"][0]["applied"])

    def test_model_validated_and_capped(self):
        old = {"newsletteredition": {"prop": "hs_email_optout"}}
        model = ScriptedClient([json.dumps([{"added": "X new", "removed": "Newsletter edition", "confidence": 1},
                                            {"added": "invented", "removed": "Rev", "confidence": 1},
                                            {"added": "Rev 2", "removed": "Rev", "confidence": 1}])])
        out = proposer.propose(["X new", "Rev 2"], ["Newsletter edition", "Rev"], old, {"hs_email_optout"}, 0.8, model=model)
        kept = {(p["added"], p["removed"]) for p in out["proposals"]}
        self.assertIn(("Rev 2", "Rev"), kept)
        self.assertNotIn(("X new", "Newsletter edition"), kept)
        self.assertTrue(all(p["confidence"] <= 0.8 for p in out["proposals"]))

    def test_anthropic_not_imported_offline(self):
        self.assertNotIn("anthropic", sys.modules)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def test_memory_cuts_review_on_same_fingerprint_and_deny_holds(self):
        r1 = self.e.plan(WEEK.format(p="t1"))
        self.e.approve(r1)
        self.e.remember(r1)
        r2 = self.e.plan(WEEK.format(p="t2"), now=later())
        self.assertEqual(r2["memory_status"], "applied")
        self.assertLess(r2["review_items"], r1["review_items"])
        self.assertIn("MEMORY_DENY_TOKEN", {f["code"] for f in r2["findings3"]})
        self.assertIn(3, r2["held_rows_slice3"])

    def test_memory_expires(self):
        r1 = self.e.plan(WEEK.format(p="t3"))
        self.e.remember(r1)
        r2 = self.e.plan(WEEK.format(p="t4"), now=later(120))
        self.assertEqual(r2["memory_status"], "expired")
        ops = read_json(Path(r2["run_dir"]) / "diff3.json")["ops"]
        # expired memory means the remembered 'Sales Zone' mapping is not used, so 'NA' is never written as a region
        self.assertFalse(any(o["row"] == 3 and (o.get("after") or {}).get("region") == "na" for o in ops if o["kind"] == "create_record"))

    def test_store_chain_detects_reorder(self):
        r1 = self.e.plan(WEEK.format(p="t5"))
        self.e.remember(r1)
        r2 = self.e.plan(WEEK.format(p="t6").replace("Dietary needs", "Diet"))
        self.e.remember(r2, decisions=[{"kind": "value", "subject": "region", "key": "NA", "decision": "deny"}])
        store = self.e.cfg["state_dir"] / "mapping_memory.jsonl"
        lines = store.read_text().splitlines()
        store.write_text("\n".join(reversed(lines)) + "\n")
        with self.assertRaises(memory.MemoryError_):
            memory.load_store(store)

    def test_plan_does_not_touch_sandbox(self):
        before = self.e.box.read_bytes()
        self.e.plan(WEEK.format(p="t7"))
        self.assertEqual(before, self.e.box.read_bytes())

    def test_mops_admin_tier_limit(self):
        r = self.e.plan(WEEK.format(p="t8"))
        self.assertEqual(r["tier"], "high")
        with self.assertRaises(ApprovalError):
            self.e.approve(r, who="mops-admin")


class NoAutoApprove(unittest.TestCase):
    def test_no_auto_approve_flag_in_cli_or_code(self):
        for p in list((rig.ROOT / "rig").glob("*.py")) + [rig.ROOT / "agent.py", rig.ROOT / "run_demo.py"]:
            t = p.read_text().lower()
            self.assertNotIn("--auto-approve", t)
            self.assertNotIn("auto_approve", t)


if __name__ == "__main__":
    unittest.main()
