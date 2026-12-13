# Setup

## 1. Environment

```bash
git clone https://github.com/rubianaseem/consent-failclosed-send-guard.git
cd consent-failclosed-send-guard
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Python 3.10 or newer. If DuckDB will not install, remove it from `requirements.txt`; slice 1 falls back to sqlite3 with identical results.

## 2. Sample run (offline, synthetic data)

```bash
python run_demo.py                       # whole flow, writes outputs/demo/
python agent.py plan --out outputs/run   # or step by step
python agent.py show --out outputs/run
python agent.py approve --out outputs/run --approver rubia --sha256 <hash from show> --ack-holds <held count from show>
python agent.py send --out outputs/run          # mock ESP only
python agent.py attribute --out outputs/run --outcomes sample_outcomes.csv
python agent.py attribute --out outputs/run --audience sample_legacy_audience.csv   # refused: no selection log
python agent.py verify --out outputs/run
python agent.py replay --out outputs/run --to outputs/replay
```

`--as-of` and `--now` default to fixed synthetic times so the sample stays fresh. With your own exports, pass the real times.

## 3. Optional API key

```bash
pip install -r requirements-optional.txt
cp .env.example .env    # then set ANTHROPIC_API_KEY in your shell; this repo does not read .env by itself
export ANTHROPIC_API_KEY=...
python agent.py plan --out outputs/run_with_model
```

The model only sees unrecognised, non-consent, non-instruction-shaped values, and only proposes a state for each. Proposals land in `alias_proposals.json` as `proposed_not_applied`. To accept one, a person edits `config/flag_values.json` (record the provenance), re-runs the evals and re-plans. That edit changes the validator hash, so any older approval is void.

## 4. Real data sources (read-only exports)

Use exports, not live write access. Keep raw values exactly as exported; the guard needs to see "Opted Out " with its space.

| File | HubSpot | Salesforce | ESP |
|---|---|---|---|
| `sample_contacts.csv` | contact export with Unsubscribed from all email, a hard-bounce flag, marketing contact status, your consent-basis property | - | - |
| `sample_subscriptions.csv` | subscription-type status per contact | - | - |
| `sample_suppression.csv` | your suppression or opted-out list | - | suppression list export also fine |
| `sample_salesforce_optout.csv` | - | Lead and Contact report with Email, Email Opt Out, LastModifiedDate | - |
| `sample_esp_status.csv` | - | - | member status export: email, status, updated_at |
| `sample_sync_manifest.json` | last successful export or sync time per source, in UTC | | |

Map your own column names in `fcg/pipeline.load_world` and the `CRM_FIELDS` list in `fcg/guard.py`. Then run `python agent.py plan` and read `unknown_values.csv`: on a real export the first run usually queues many values, which is the point. Add keys for values you have checked, with provenance, and re-run.

## 5. Extending with Cursor, Claude Code, Codex CLI or Grok

Open the folder and point the agent at `CLAUDE.md` (Claude Code) or `AGENTS.md` (others). Good first tasks: map your export columns, add a source to `config/sources.json`, or add a new failure scenario to `evals/failure_suite.py`. Ask the agent to run the four verification commands and to report held-out numbers without tuning on them. The agent cannot approve: agent identities are refused in code.

## 6. Troubleshooting

- `refused: ... SOURCE_SYNC_STALE`: your sync manifest is older than `max_age_hours` in `config/sources.json`. Re-export; do not edit the timestamp.
- `refused: ... changed since review`: a reviewed file or validator changed after approval. Re-plan and re-approve.
- `refused: confirm you reviewed the held contacts`: pass `--ack-holds` with the held count shown by `show`.
- `held-out cases changed since they were locked`: `evals/cases_v2/heldout.json` was edited. Restore it from git.
- Everything is held: your values are not in the registry yet. That is fail-closed working; review the queue.
- `already holds a finished run`: use a new `--out` folder.
