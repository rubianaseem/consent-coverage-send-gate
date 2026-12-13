# CLAUDE.md

Context for Claude Code (and other coding agents) working in this repo.

## What this is
Slice 2 of my Marketing Operations flagship. Slice 1 (`ccp/`, vendored unchanged from crm-change-control-plane) plans CRM imports and
change requests. `cig/` adds a fail-closed picklist registry with provenance, a dropped-column gate, a sourced header vocabulary,
lifecycle placement checks, obfuscated PII detection, field-by-field blank semantics, validated model proposals that are never applied,
a reviewed registry-growth workflow, and one approval bound to the reviewed files plus validator, config and registry source. Synthetic data only.

## Rules you must keep
- An unrecognised picklist value is HOLD plus a queue entry. Never add a fallback that guesses the closest option.
- Consent and opt-out properties have no alias table. `cig.registry.load_registry` refuses a registry that lists one.
- New registry or vocabulary keys come from the dev pool or a cited vendor document, each with a `source`. `tests/test_core.py` checks provenance. Never add a key because a held-out case missed it.
- A blank cell never writes, never clears an existing value and never counts as consent. Rules per field are in `config/blank_semantics.json`.
- A model may only write `proposals.json`. No code reads it back into a mapping or the registry; a test scans for that.
- Instruction-shaped headers and cells never reach a prompt, packet, mapping file or log; only a SHA-256 prefix.
- No apply without `cig.approval.verify_approval()`. No auto-approve flag, no default approver, no agent approver. Registry growth needs its own approved diff.
- Do not edit `ccp/` (tests check its hashes) or `evals/cases_v2/heldout.json` (the lock refuses the run). Build a cases_v3 instead.
- No real CRM or Clay clients. A live connector is a separate reviewed change. No emojis in docs. No raw email addresses in logs.

## Commands
```bash
python run_demo.py
python run_evals.py
python -m evals.failure_suite
python -m unittest discover -s tests -t .
```
All four must pass before a change is done. Report held-out misses in docs/EVALUATION.md; do not hide them.
