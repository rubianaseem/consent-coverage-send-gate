# CLAUDE.md

Slice 3 of the CRM import flagship (Marketing Operations). Owner: Rubia Naseem.

## Rules for any agent working here
- No CRM writes, no sends, no Clay, no deletes. Connectors read a local fixture server on 127.0.0.1 with GET only. Apply writes a local sandbox JSON file only.
- `vendor/crm-import-failclosed-gate/` is slice 2 (with slice 1 inside) copied unchanged at commit 7ab75fe. `tests/test_vendored.py` pins all 129 files by SHA-256. Do not edit it; fixes belong upstream.
- Memory can only remove review work for an exact header-set match. Consent and opt-out decisions are never remembered. Deny entries only tighten. Do not add fuzzy reuse.
- A model may add near-match proposals (applied=false, confidence capped at 0.8). It can never approve, never remove a hold and never write memory.
- Approval is a named human (agent identities in `config/approvers.json` are refused), the full SHA-256 and the acknowledged item count. Do not add an auto-approve flag or default approver.
- Do not edit `evals3/cases_v3/*.json` or `evals3/cases_v3.lock.json` by hand. Change `evals3/build_cases_v3.py`, bump the version and log it in `evals3/heldout_runs.md`.
- Report only numbers produced by `python run_evals.py --write` or `python run_demo.py`. Say where slice 3 does not improve.
- README: first person as Rubia, about 700 words, never over 900, no emojis anywhere.

## Commands
python run_demo.py | python run_evals.py --write | python -m evals3.failure_suite3 | python -m unittest discover -s tests -t .

## Map
rig/ (connectors, fixtures, schema_diff, memory, proposer, coverage, approval3, pipeline3), config/, evals3/, agent.py, docs/.
