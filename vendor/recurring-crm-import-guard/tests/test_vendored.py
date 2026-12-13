import hashlib
import json
import unittest

import rig


class VendoredUnchanged(unittest.TestCase):
    def test_every_pinned_file_matches(self):
        pins = (rig.ROOT / "vendor" / "VENDOR.sha256").read_text().splitlines()
        self.assertGreater(len(pins), 100)
        for line in pins:
            h, f = line.split("  ", 1)
            self.assertEqual(hashlib.sha256((rig.VENDOR / f).read_bytes()).hexdigest(), h, f"{f} differs from its pin")

    def test_slice1_is_inside_slice2(self):
        text = (rig.ROOT / "vendor" / "VENDOR.sha256").read_text()
        self.assertIn("ccp/VENDORED.sha256", text)
        self.assertIn("cig/gate.py", text)


class CaseSetLocked(unittest.TestCase):
    def test_splits_match_lock(self):
        lock = json.loads((rig.ROOT / "evals3" / "cases_v3.lock.json").read_text())
        for s in ("dev", "heldout"):
            h = hashlib.sha256((rig.ROOT / "evals3" / "cases_v3" / f"{s}.json").read_bytes()).hexdigest()
            self.assertEqual(h, lock[f"{s}_sha256"])
        self.assertEqual(lock["rig_files_at_lock"], [])

    def test_builder_reproduces_bytes(self):
        from evals3 import build_cases_v3 as B
        for s in ("dev", "heldout"):
            self.assertEqual(B.dump(B.build(s)), (rig.ROOT / "evals3" / "cases_v3" / f"{s}.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
