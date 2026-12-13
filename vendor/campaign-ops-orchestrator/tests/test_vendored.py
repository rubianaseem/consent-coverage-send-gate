import unittest
from pathlib import Path

import ops3
from cpo.util import sha256_file


class VendoredUnchanged(unittest.TestCase):
    def test_every_pinned_file_matches(self):
        pins = (ops3.ROOT / "vendor" / "VENDOR.sha256").read_text().splitlines()
        self.assertGreater(len(pins), 70)
        for line in pins:
            h, f = line.split("  ", 1)
            self.assertEqual(sha256_file(ops3.VENDOR / f), h, f"{f} differs from its pin")

    def test_slice1_is_inside_slice2_pins(self):
        text = (ops3.ROOT / "vendor" / "VENDOR.sha256").read_text()
        self.assertIn("cpo/preflight.py", text)
        self.assertIn("fcg/guard.py", text)


if __name__ == "__main__":
    unittest.main()
