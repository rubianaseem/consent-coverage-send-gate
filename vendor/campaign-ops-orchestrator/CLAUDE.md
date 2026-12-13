# CLAUDE.md

Slice 3 of the Campaign Ops Orchestrator (Marketing Automation flagship). Owner: Rubia Naseem.

## Rules for any agent working here
- No CRM or ESP writes, no sends, no Clay, no deletes. Connectors talk to local mock servers on 127.0.0.1 only and use GET only.
- `vendor/` is slice 2 (with slice 1 inside) copied unchanged. `tests/test_vendored.py` pins every file by SHA-256. Do not edit it; fixes belong upstream.
- Consent values are never auto-mapped. A model may propose, can tighten, can never loosen alone, can never approve.
- Approval is a named human plus the full SHA-256 of the reviewed files plus the loosening count. Do not add an auto-approve flag or default approver.
- Do not edit `evals/cases_v1/*.json` or `evals/cases_v1.lock.json` by hand. Change `evals/build_cases.py`, bump the version, and log it in `evals/heldout_runs.md`.
- Report only numbers produced by `python run_evals.py --write` or the demo. State where slice 3 does not improve.
- README: first person as Rubia, about 700 words, never over 900, no emojis anywhere.

## Commands
python run_demo.py | python run_evals.py --write | python -m evals.failure_suite3 | python -m unittest discover -s tests -t .
