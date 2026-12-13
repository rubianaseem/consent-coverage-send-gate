"""Slice 4 of the Campaign Ops Orchestrator: send-time Salesforce coverage, symbol-aware value proposals, and an
execution step that can only remove recipients from what a named human approved.

Earlier slices live unchanged under vendor/ (pinned by vendor/VENDOR.sha256):
  vendor/campaign-ops-orchestrator   F4 slice 3 (ops3), which vendors slice 2 (fcg) and slice 1 (cpo)
  vendor/recurring-crm-import-guard  F2 slice 3 (rig), whose rig/coverage.py and rig/connectors.Http are reused here
Paths are appended, so this repo's own evals/ and tests/ packages win over the vendored ones.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
S3 = ROOT / "vendor" / "campaign-ops-orchestrator"
F2 = ROOT / "vendor" / "recurring-crm-import-guard"
for _p in (S3, F2):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import ops3  # noqa: E402,F401  (adds slice 2 / slice 1 to sys.path)
import rig  # noqa: E402,F401  (adds F2 slice 2 to sys.path)

FMT = "%Y-%m-%dT%H:%M:%SZ"
