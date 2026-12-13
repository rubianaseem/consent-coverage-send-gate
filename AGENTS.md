# Instructions for coding agents

Repo: consent-coverage-send-gate (slice 4 of my Marketing Automation flagship). Python 3.10+, standard library only.

## Run before every commit

```bash
python run_demo.py --out /tmp/demo-$$
python run_evals.py --split dev
python -m evals.failure_suite4
python -m unittest discover -s tests
```

## Hard rules

- Never edit anything under `vendor/`. Pins are checked by the demo, the suite and the tests. If a vendored behaviour must change, it belongs in a new slice of that repo.
- Never add an auto-approve flag, a default approver, or a code path that sends without `release.verify_approval`.
- Execution may only remove recipients. Never let it add or re-plan.
- A failed or stale read must hold the release. Never treat it as clean.
- A model may propose. Its loosening never applies without the deterministic proposer agreeing and a named human approving.
- No real CRM writes, real sends, Clay calls or deletes. Connectors are read-only.
- Do not edit `evals/cases_v2/*` or the lock. New cases go into a new version, and any look at held-out is logged in `evals/heldout_runs.md`.
- Report only numbers printed by `run_evals.py`.
- No emojis in any file. Keep README.md at 900 words or fewer.
- No credentials in files, logs or outputs. Keys come from environment variables.

## Map

- `ops4/connectors4.py`: four read-only coverage reads (retries, freshness, resume)
- `ops4/coverage_gate.py`: wraps vendored `rig/coverage.py`, maps codes to actions
- `ops4/registry4.py`, `ops4/screen4.py`: symbol-aware proposer, instruction screen, model never loosens alone
- `ops4/release.py`: plan, approve, verify, execute (remove-only)
- `ops4/fixtures4.py`: mock Salesforce and HubSpot servers with fault injection
- `evals/`: locked cases, harness, failure suite
