# Setup

## 1. Fresh virtual environment (no API key)

```bash
git clone https://github.com/rubianaseem/campaign-ops-orchestrator
cd campaign-ops-orchestrator
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt     # nothing to install: standard library only
python run_demo.py                  # sync, registry growth, approval, re-run, holdout programme
python run_evals.py --write         # about 40 seconds; writes evals/results.json and evals/report.md
python -m evals.failure_suite3
python -m unittest discover -s tests -t .
```

Each demo run writes to a fresh `outputs/demo_NNN/` folder. Nothing is deleted or overwritten.

## 2. Step by step by hand

```bash
python agent.py sync --out outputs/run
python agent.py propose --out outputs/run          # prints the exact approve command with the hash
# read outputs/run/registry/registry_review.md and registry_evidence.json first
python agent.py approve-registry --out outputs/run --approver <your id> --sha256 <64 hex> --ack-loosening <N>
python agent.py apply-registry --out outputs/run   # writes outputs/run/registry_approved.json
python agent.py programme --out outputs/programme
```

Approvers are named humans in `config/approvers.json`. Add yourself there (this changes a hashed file, which is intended). Agent, model and service identities are refused in code.

## 3. Optional Claude proposals

`pip install -r requirements-optional.txt`, then set `ANTHROPIC_API_KEY` in your shell. The model only adds proposals. It can tighten, never loosen on its own, never approve. Without a key the offline proposer runs. I have not run a live Claude test; the model path is tested with a scripted fake model.

## 4. Pointing at real data sources

The connectors are mocks. To use real exports first, put your CRM, ESP and Salesforce exports in the sample CSV shapes (`sample_contacts.csv`, `sample_subscriptions.csv`, `sample_suppression.csv`, `sample_esp_events.csv`, `sample_salesforce_optout.csv`) and run the demo flow against them. To write real connectors, keep them read-only: use a read-scoped token from your own secret store, GET endpoints only, and keep the acceptance rules in `ops3/connectors.py` (own timestamps, truncation, drift, regression). Check the real field names, paging and rate-limit headers against each vendor's current documentation; the mock shapes are simplified and unverified against live accounts. Never put credentials in this repo.

## 5. Extending with a coding agent

Open the folder in Cursor, Claude Code, Codex CLI or Grok and point it at `CLAUDE.md` and `AGENTS.md`. Good first tasks: add a field to the registry lexicon, add a connector scenario to `evals/build_cases.py` (bump the version, log it), add a coverage check for contacts outside the Salesforce sync segment. Ask it to run the four commands before it says it is done. Do not let it edit `vendor/`.

## 6. Troubleshooting

- `differs from its pin`: something in `vendor/` changed. Restore it from git.
- `does not match evals/cases_v1.lock.json`: a locked case file was edited. Change `evals/build_cases.py` instead and bump the version.
- `approval is void`: a reviewed file, the lexicon, a policy or the validator source changed after review. Run `propose` again.
- `approval expired`: approvals last 24 hours.
- Sync `FETCH_FAILED` or `TRUNCATED_SUSPECT`: by design no exports and no manifest entry are written for that source.
- Port errors: the fixtures bind a random free port on 127.0.0.1; a firewall that blocks loopback will stop them.
