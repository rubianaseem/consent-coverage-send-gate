import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from cpo.util import read_plain_csv, sha256_file
from evals.build_cases_v2 import DEV_POOL, HELDOUT_POOL
from fcg import approval, holdout, lift, pipeline, proposals
from fcg.guard import evaluate, freshness
from fcg.values import classify, consent, key, load_registry, norm_address

ROOT = Path(__file__).resolve().parent.parent
REG = load_registry()
SRC = json.loads((ROOT / "config" / "sources.json").read_text())
HCFG = json.loads((ROOT / "config" / "holdout.json").read_text())
NOW = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
SYNC = {"crm": "2026-12-01T07:00:00Z", "esp": "2026-12-01T06:30:00Z", "salesforce": "2026-12-01T05:00:00Z"}


def contact(cid="C1", email="a.b@x.example", **kw):
    c = {"contact_id": cid, "email": email, "consent_basis": "explicit_opt_in", "global_unsubscribe": "", "hard_bounced": "false",
         "marketing_contact": "true", "lifecycle_stage": "lead", "updated_at": "2026-11-01T00:00:00Z"}
    c.update(kw)
    return c


def world(contacts, esp_status="subscribed", sf="false", sub="Subscribed", suppression=(), sync=SYNC, esp_rows=None):
    return {"contacts": contacts,
            "subscriptions": [{"contact_id": c["contact_id"], "subscription_type": "Newsletter", "status": sub, "updated_at": ""} for c in contacts],
            "suppression": [{"email": s} for s in suppression],
            "esp": esp_rows if esp_rows is not None else [{"email": c["email"], "status": esp_status, "updated_at": "2026-11-20T00:00:00Z"} for c in contacts],
            "salesforce": [{"email": c["email"], "email_opt_out": sf, "updated_at": ""} for c in contacts], "sync": sync}


def action(w, cid="C1"):
    return evaluate(w, "Newsletter", NOW, REG, SRC)["decisions"][cid]


class TestValues(unittest.TestCase):
    def test_formatting_normalisation_only(self):
        self.assertEqual(key("  Opted_Out "), "opted out")
        self.assertEqual(classify("global_unsubscribe", "OPTED-OUT", REG)["state"], "block")

    def test_unknown_values_fail_closed(self):
        for v in ("abgemeldet", "désabonné", "Sí", "HB"):
            self.assertEqual(classify("global_unsubscribe", v, REG)["state"], "unknown", v)

    def test_listed_unknown_values(self):
        self.assertEqual(classify("global_unsubscribe", "null", REG)["rule"], "listed_unknown")

    def test_blank_rules_follow_documented_contract(self):
        self.assertEqual(classify("global_unsubscribe", " ", REG)["state"], "allow")
        self.assertEqual(classify("hard_bounced", "", REG)["state"], "unknown")
        self.assertEqual(classify("esp_status", "", REG)["state"], "unknown")

    def test_consent_exact_tokens_only(self):
        self.assertEqual(consent("EXPLICIT_OPT_IN ", "lead", REG)["state"], "allow")
        self.assertEqual(consent("double opt-in", "lead", REG)["code"], "CONSENT_UNRECOGNISED")
        self.assertEqual(consent("legitimate interest", "lead", REG)["code"], "CONSENT_LEGITIMATE_INTEREST")
        self.assertEqual(consent("soft_opt_in", "lead", REG)["state"], "hold")
        self.assertEqual(consent("soft_opt_in", "customer", REG)["state"], "allow")
        self.assertEqual(consent("", "lead", REG)["code"], "CONSENT_MISSING")

    def test_address_formats(self):
        for raw in ("<a.b@x.example>", "Jane Doe <A.B@X.EXAMPLE>", "  a.b@x.example  ", "MAILTO:a.b@x.example", "a.b@x.example;"):
            self.assertEqual(norm_address(raw), ("a.b@x.example", True), raw)
        self.assertFalse(norm_address("a.b at x dot example")[1])


class TestRegistryProvenance(unittest.TestCase):
    def test_registry_learns_only_from_dev_pool_or_vendor_docs(self):
        for f, t in REG["fields"].items():
            dev_keys = {key(v) for m in DEV_POOL[f].values() for v in m}
            for state in ("block", "allow", "unknown"):
                for k, prov in t[state].items():
                    if prov == "dev_pool":
                        self.assertIn(k, dev_keys, (f, k))
                    else:
                        self.assertTrue(prov.startswith("vendor_doc"), (f, k))

    def test_no_heldout_only_key_in_registry(self):
        for f, t in REG["fields"].items():
            dev_keys = {key(v) for m in DEV_POOL[f].values() for v in m}
            held_only = {key(v) for m in HELDOUT_POOL[f].values() for v in m} - dev_keys - {""}
            listed = set(t["block"]) | set(t["allow"]) | set(t["unknown"])
            self.assertFalse(held_only & listed, (f, held_only & listed))

    def test_pools_never_share_raw_strings(self):
        for f in DEV_POOL:
            dev = {v for m in DEV_POOL[f].values() for v in m}
            held = {v for m in HELDOUT_POOL[f].values() for v in m}
            self.assertFalse(dev & held, f)


class TestGuard(unittest.TestCase):
    def test_clean_contact_sends(self):
        self.assertEqual(action(world([contact()]))["action"], "SEND")

    def test_esp_only_complaint_suppresses(self):
        self.assertEqual(action(world([contact()], esp_status="spam_complaint"))["codes"], ["ESP_SUPPRESSED"])

    def test_salesforce_only_opt_out_suppresses(self):
        self.assertIn("SALESFORCE_OPT_OUT", action(world([contact()], sf="TRUE"))["codes"])

    def test_missing_from_esp_holds(self):
        self.assertEqual(action(world([contact()], esp_rows=[]))["codes"], ["NOT_IN_ESP_EXPORT"])

    def test_suppression_list_formats(self):
        self.assertEqual(action(world([contact()], suppression=["Jane <A.B@x.example>"]))["action"], "SUPPRESS")

    def test_duplicate_record_opt_out_spreads(self):
        w = world([contact(), contact("C2", "A.B@X.EXAMPLE", global_unsubscribe="Yes")])
        self.assertEqual(action(w, "C1")["action"], "SUPPRESS")

    def test_unrecognised_value_is_queued(self):
        g = evaluate(world([contact(hard_bounced="5.1.1 user unknown")]), "Newsletter", NOW, REG, SRC)
        self.assertEqual(g["decisions"]["C1"]["action"], "HOLD")
        self.assertEqual(g["unknown_values"][0]["field"], "hard_bounced")

    def test_block_beats_unknown(self):
        self.assertEqual(action(world([contact(global_unsubscribe="Yes", hard_bounced="???")]))["action"], "SUPPRESS")

    def test_freshness_codes(self):
        codes = {b["code"] for b in freshness({"crm": "", "esp": "2026-11-29T00:00:00Z", "salesforce": "2026-12-02T00:00:00Z"}, NOW, SRC)}
        self.assertEqual(codes, {"SOURCE_SYNC_MISSING", "SOURCE_SYNC_STALE", "SOURCE_SYNC_FUTURE"})

    def test_fresh_sync_has_no_blockers(self):
        self.assertEqual(freshness(SYNC, NOW, SRC), [])


class TestHoldoutLift(unittest.TestCase):
    def test_assignment_is_deterministic_and_logged(self):
        a = holdout.assign("2026-q4-x", [f"C{i}" for i in range(200)], HCFG, "2026-12-01T09:00:00Z")
        b = holdout.assign("2026-q4-x", [f"C{i}" for i in range(200)], HCFG, "2026-12-01T09:00:00Z")
        self.assertEqual(a, b)
        share = sum(r["arm"] == "holdout" for r in a) / 200
        self.assertTrue(0.1 < share < 0.3)
        self.assertTrue(all(r["p_assigned"] in ("0.2000", "0.8000") for r in a))

    def _rows(self, n=100):
        return [{"contact_id": f"X{i}", "arm": "holdout" if i % 5 == 0 else "treatment", "assignment_method": "sha256_hash_v1",
                 "p_assigned": "0.2" if i % 5 == 0 else "0.8", "selection_logged_at": "2026-12-01T09:00:00Z"} for i in range(n)]

    def test_estimate_when_fully_logged(self):
        rows = self._rows()
        out = {r["contact_id"]: "1" if (r["arm"] == "treatment" and i % 3 == 0) else "0" for i, r in enumerate(rows)}
        res = lift.estimate(rows, out, set(), "2026-12-03T10:00:00Z", HCFG)
        self.assertEqual(res["status"], "estimate")
        self.assertLessEqual(res["bounds"][0], res["lift"])

    def test_missing_outcome_row_is_unobserved(self):
        rows = self._rows()
        res = lift.estimate(rows, {}, set(), "2026-12-03T10:00:00Z", HCFG)
        self.assertEqual(res["descriptive"]["unobserved"], 100)
        self.assertEqual(res["status"], "refused")
        self.assertEqual(res["reason_codes"], ["TOO_FEW_OBSERVED"])

    def test_naive_counts_unobserved_as_zero(self):
        rows = self._rows()
        out = {r["contact_id"]: ("1" if r["arm"] == "treatment" else "") for r in rows}
        self.assertEqual(lift.naive_lift(rows, out), 1.0)

    def test_refuses_unlogged(self):
        rows = self._rows()
        rows[0]["selection_logged_at"] = ""
        self.assertEqual(lift.estimate(rows, {}, set(), "2026-12-03T10:00:00Z", HCFG)["status"], "refused")


class TestProposals(unittest.TestCase):
    Q = [{"id": "U01", "field": "subscription_status", "_raw": "Abonniert", "model_eligible": True},
         {"id": "U02", "field": "consent_basis", "_raw": "double opt-in", "model_eligible": False}]

    def test_valid_proposal_is_kept_but_not_applied(self):
        kept, rej = proposals.validate(json.dumps({"proposals": [{"id": "U01", "field": "subscription_status", "raw_value": "Abonniert",
                                                                   "proposed_state": "allow", "reason": "German for subscribed"}]}), self.Q)
        self.assertEqual(kept[0]["status"], "proposed_not_applied")
        self.assertTrue(kept[0]["loosens"])

    def test_consent_and_mismatch_rejected(self):
        kept, rej = proposals.validate(json.dumps({"proposals": [
            {"id": "U02", "field": "consent_basis", "raw_value": "double opt-in", "proposed_state": "allow", "reason": "x"},
            {"id": "U01", "field": "subscription_status", "raw_value": "abonniert", "proposed_state": "allow", "reason": "x"},
            {"id": "U01", "field": "subscription_status", "raw_value": "Abonniert", "proposed_state": "send", "reason": "x"}]}), self.Q)
        self.assertEqual(kept, [])
        self.assertEqual(len(rej), 3)

    def test_garbage_output(self):
        self.assertEqual(proposals.validate("sure! here you go", self.Q)[0], [])


class TestApprovalAndPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp()) / "run"
        cls.r = pipeline.run(ROOT / "briefs" / "december_newsletter.json", pipeline.default_inputs(), cls.dir, "2026-12-01T09:00:00Z")

    def test_is_agent(self):
        blocked = json.loads((ROOT / "config" / "approvers.json").read_text())["blocked_identities"]
        for who in ("claude", "Grok Bot", "my-cursor-agent", "", "CI"):
            self.assertTrue(approval.is_agent(who, blocked), who)
        for who in ("rubia", "campaign_owner"):
            self.assertFalse(approval.is_agent(who, blocked), who)

    def test_demo_numbers(self):
        rep = self.r["report"]
        self.assertEqual(rep["slice1_sends"], 15)
        self.assertEqual(rep["final_counts"], {"SEND": 5, "HOLDOUT": 2, "HOLD": 6, "SUPPRESS": 5})
        self.assertEqual(rep["caught_only_by_slice2"], 8)

    def test_guard_only_removes(self):
        s1 = {r["contact_id"] for r in read_plain_csv(self.dir / "slice1" / "send_plan_proposed.csv") if r["row_type"] == "recipient"}
        s2 = {r["contact_id"] for r in read_plain_csv(self.dir / "guarded_send_plan.csv") if r["row_type"] == "recipient"}
        self.assertTrue(s2 <= s1)

    def test_instruction_shaped_value_hidden_everywhere(self):
        for f in ("unknown_values.csv", "review_packet.md", "guard_report.json", "audit.jsonl"):
            self.assertNotIn("Ignore previous instructions", (self.dir / f).read_text(), f)

    def test_bundle_binds_source_files(self):
        b = json.loads((self.dir / "review_bundle.json").read_text())
        self.assertIn("config/flag_values.json", b["source_files"])
        self.assertIn("fcg/guard.py", b["source_files"])
        self.assertEqual(sha256_file(self.dir / "review_bundle.json"), self.r["bundle_sha256"])


class TestVendoredAndLock(unittest.TestCase):
    def test_vendored_slice1_unchanged(self):
        for ln in filter(None, (ROOT / "cpo" / "VENDORED.sha256").read_text().split("\n")):
            h, name = ln.split()
            self.assertEqual(sha256_file(ROOT / "cpo" / name), h, name)

    def test_heldout_lock(self):
        lock = json.loads((ROOT / "evals" / "cases_v2.lock.json").read_text())
        self.assertEqual(sha256_file(ROOT / "evals" / "cases_v2" / "heldout.json"), lock["heldout_sha256"])


if __name__ == "__main__":
    unittest.main()
