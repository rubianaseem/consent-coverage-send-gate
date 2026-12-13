"""Slice 3 of my Marketing Operations flagship: recurring CRM imports on top of the vendored slice 2 gate.

Slice 2 (crm-import-failclosed-gate, with slice 1 inside it) lives unchanged under vendor/ and is pinned by
vendor/VENDOR.sha256. This package only adds code around it.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor" / "crm-import-failclosed-gate"
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))  # appended so this repo's agent.py and run_*.py win over the vendored ones
