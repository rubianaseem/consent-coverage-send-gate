"""Slice 3 of the Campaign Ops Orchestrator. Imports slice 2 (and slice 1 inside it) from vendor/, unchanged."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor" / "consent-failclosed-send-guard"
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))  # appended so this repo's evals/ and tests/ win over the vendored ones
