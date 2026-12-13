"""Command line for slice 4 on the sample CSVs (SYNTHETIC DATA). Every step is separate and nothing is sent for real.

  python agent.py registry-review --run outputs/cli          held values -> proposals -> registry_review/ (prints the hash)
  python agent.py registry-approve --run outputs/cli --sha <64 hex> --approver rubia --ack-loosening N
  python agent.py plan    --run outputs/cli                  T0 coverage reads + slice 2 guard -> release/ (prints the hash)
  python agent.py approve --run outputs/cli --sha <64 hex> --approver rubia --ack-send-count N
  python agent.py execute --run outputs/cli                  T1 re-read, remove-only, MockESP (outputs/cli/esp_state.json)
Times are the sample world's fixed clock (T0 2026-12-12 09:00 UTC, T1 15:00 UTC). There is no auto-approve option.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

import ops4
from ops4 import ROOT, S3, pipeline4 as P, registry4 as r4, release, screen4
from cpo.esp_mock import MockESP  # noqa: E402
from cpo.llm import get_client  # noqa: E402
from fcg import proposals as s2prop  # noqa: E402
from fcg.guard import evaluate  # noqa: E402
from fcg.values import load_registry  # noqa: E402
from ops3 import registry_growth as rg  # noqa: E402

S2V = S3 / "vendor" / "consent-failclosed-send-guard"
POL = json.loads((ROOT / "config" / "coverage_policy.json").read_text())
SRC = json.loads((S2V / "config" / "sources.json").read_text())
SYM = json.loads((ROOT / "config" / "symbols.json").read_text())


def registry(run: Path) -> tuple[dict, str]:
    p = run / "registry_review" / "registry_approved.json"
    if p.exists():
        return json.loads(p.read_text()), "approved in registry_review/"
    return load_registry(S2V / "config" / "flag_values.json"), "slice 2 registry as shipped"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["registry-review", "registry-approve", "plan", "approve", "execute"])
    ap.add_argument("--run", default=str(ROOT / "outputs" / "cli"))
    ap.add_argument("--sha")
    ap.add_argument("--approver")
    ap.add_argument("--ack-loosening", type=int)
    ap.add_argument("--ack-send-count", type=int)
    a = ap.parse_args(argv)
    run = Path(a.run)
    W = P.from_samples()
    t0, t1 = P.dt(W["t0"]), P.dt(W["t1"])
    try:
        if a.cmd == "registry-review":
            reg0 = load_registry(S2V / "config" / "flag_values.json")
            w0 = P.s2_world(W, "t0")
            g = evaluate(w0, "Newsletter", t0, reg0, SRC)
            q, hidden = screen4.harden_queue(s2prop.build_queue(g["unknown_values"], reg0), SYM)
            ev = rg.evidence_from_world(q, g["unknown_values"], w0, reg0)
            res = r4.build_proposals4(q, reg0, ev, client=get_client())
            info = r4.prepare_review4(run / "registry_review", reg0, q, ev, res, t0)
            print(f"mode: {res['mode']}\nreview: {run / 'registry_review' / 'registry_review.md'}\nsha256: {info['review_sha256']}\n"
                  f"changes: {info['changes']} ({info['loosening_count']} loosen); hidden as instruction-shaped: {hidden}")
        elif a.cmd == "registry-approve":
            rd = run / "registry_review"
            r4.approve4(rd, a.sha, a.approver, t0, a.ack_loosening)
            reg = r4.apply4(rd, load_registry(S2V / "config" / "flag_values.json"), t0)
            (rd / "registry_approved.json").write_text(json.dumps(reg, indent=1, sort_keys=True, ensure_ascii=True) + "\n")
            print(f"approved; new registry written to {rd / 'registry_approved.json'} (config/ and vendor/ untouched)")
        elif a.cmd == "plan":
            reg, label = registry(run)
            p = release.plan(run / "release", "2026-12-newsletter", P.s2_world(W, "t0"), "Newsletter", t0, reg, SRC,
                             P.read_coverage(W, "t0", POL, run_dir=run / "reads_t0"), registry_label=label)
            print(f"registry: {label}\nSEND {p['counts']['SEND']}, HOLD {p['counts']['HOLD']}, SUPPRESS {p['counts']['SUPPRESS']}; "
                  f"stopped by coverage: {', '.join(p['moved']) or 'none'}\nreview: {run / 'release' / 'release_review.md'}\nsha256: {p['review_sha256']}")
        elif a.cmd == "approve":
            release.approve(run / "release", a.sha, a.approver, t0 + timedelta(minutes=30), a.ack_send_count)
            print("approved")
        else:
            ex = release.execute(run / "release", t1, P.read_coverage(W, "t1", POL, run_dir=run / "reads_t1"), MockESP(run / "esp_state.json"))
            print(json.dumps({k: v for k, v in ex.items()}, indent=1, sort_keys=True))
    except (release.ReleaseError, rg.RegistryApprovalError) as e:
        print(f"refused: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
