# CLAUDE.md

Context for Claude Code (and other coding agents) working in this repo.

## What this is
Slice 2 of my Marketing Automation flagship. Slice 1 (`cpo/`, vendored unchanged from campaign-preflight-orchestrator) plans the
campaign. The guard in `fcg/` re-reads the raw exports and can only remove recipients: fail-closed value registry, cross-system
reconciliation, source freshness gate, logged holdout, selection-aware lift, alias proposals that are never applied, and one
approval bound to the reviewed files plus the validator source. Synthetic data only.

## Rules you must keep
- Unknown consent, unsubscribe, bounce, subscription or ESP values are HOLD. Never add a fallback that turns an unknown value into "no".
- Consent has no alias table. Only the canonical tokens in `config/flag_values.json` are accepted.
- New registry keys come from the dev pool or a cited vendor document. `tests/test_core.py` checks provenance. Never add a key because a held-out case missed it.
- Most restrictive wins across systems. A newer "subscribed" row never lifts an older opt-out.
- A model may only propose mappings into `alias_proposals.json`. No code reads proposals back into the registry.
- Instruction-shaped values never reach a prompt, packet or log; only their SHA-256 prefix.
- No send without `fcg.approval.verify_approval()` and the send-time freshness gate passing. No auto-approve flag, no default approver, no agent approver.
- Lift needs `arm`, `assignment_method`, `p_assigned`, `selection_logged_at` on every row. Unobserved is never negative.
- Do not edit `cpo/` (tests check its hashes) or `evals/cases_v2/heldout.json` (the lock refuses the run). Build a cases_v3 instead.
- No real ESP, CRM or Clay clients. A live connector is a separate reviewed change. No emojis in docs. No raw email addresses in logs.

## Commands
```bash
python run_demo.py
python run_evals.py
python -m evals.failure_suite
python -m unittest discover -s tests -t .
```
All four must pass before a change is done. Report held-out misses in docs/EVALUATION.md; do not hide them.
