# Setup

Everything runs locally on Python 3.10+ with the standard library. No API key, no CRM account and no network access are needed for the demo, tests or evals.

## 1. Virtual environment

```bash
git clone https://github.com/rubianaseem/recurring-crm-import-guard.git
cd recurring-crm-import-guard
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # stdlib only; nothing is installed
```

## 2. Sample run

```bash
python run_demo.py                       # three synthetic weeks, fixed clock, about 1 second
python run_evals.py --write              # dev and held-out, writes evals3/report.md and results.json
python -m evals3.failure_suite3          # 19 failure scenarios
python -m unittest discover -s tests -t .
```

Step by step with the CLI (state in `.state/`, runs in `outputs/runs/`):

```bash
python agent.py plan sample_week1_event_export.csv
python agent.py show <run_dir>
python agent.py memory-diff <run_dir> --decisions sample_memory_decisions.csv
python agent.py memory-approve <run_dir> --approver rubia --sha256 <sha256 of memory_diff.json>
python agent.py plan sample_week2_event_export.csv
python agent.py approve <run_dir> --approver rubia --sha256 <sha256 of review_bundle3.json> --ack-items <N>
python agent.py apply <run_dir>          # local sandbox file only
python agent.py rollback <run_dir>
python agent.py verify-trace <run_dir>
```

`show` prints the hashes and the item count. Read `review_packet3.md` before you approve; that is the point of the gate.

## 3. Optional API key

```bash
pip install -r requirements-optional.txt
cp .env.example .env                     # then set ANTHROPIC_API_KEY in your shell
export ANTHROPIC_API_KEY=...
```

With a key, Claude is asked only when an export's header set is a near match to a reviewed one (one or two headers changed). It can suggest that a new header is a renamed old one. Suggestions are validated against the old decisions, capped at 0.8 confidence, written with `applied=false`, and need the same human memory approval as anything else. I have only tested this path with a scripted fake client.

## 4. Real data sources (not implemented here)

The connectors in `rig/connectors.py` speak the documented response shapes but only to the local fixture server. To wire real sources, write a separate module and keep it read-only:

- HubSpot: a private app with read scopes for contacts, contact schemas and lists. Endpoints used: `GET /crm/v3/properties/contacts`, `GET /crm/v3/lists/{listId}/memberships`, `GET /crm/v3/objects/contacts`.
- Salesforce: a connected app with the `api` scope and a read-only integration user. Endpoints used: `GET /services/data/vXX.X/sobjects/Contact/describe` (with `If-Modified-Since`) and `GET /services/data/vXX.X/query`.
- Keep tokens in environment variables or a secret manager, never in config files. Start against a sandbox portal and org.
- Re-check field names and paging against the live docs before trusting any verdict. Fixture shapes are not verified against live APIs.

## 5. Extending with Cursor, Claude Code, Codex CLI or Grok

Open the folder and point the agent at `CLAUDE.md` and `AGENTS.md`. Good first tasks:

- "Add a connector for Salesforce Lead describe, read-only, with fixture cases in evals3 dev only."
- "Add a deny rule type for a value pattern, with a failure-suite scenario."
- "Replace portal_dependencies.json with a read of workflow and list filters from a fixture."

Ask it to run the three commands in AGENTS.md and show the report diff before you accept changes.

## 6. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `STALE_SERVER_DATE` on every connector | The source clock is older than `max_server_age_minutes`. In the demo the clock is fixed; with real data, check the source, not your laptop clock. |
| `MEMORY_STORE_INVALID` | The memory JSONL hash chain does not verify (edited by hand). Memory is disabled until you restore the file from version control or start a new store. |
| `memory partial` or `none` when you expected `applied` | Header set changed, memory older than 90 days, or the property definition changed. See `memory_reuse.json` in the run folder. |
| Approval refused | Short hash, wrong item count, agent identity, expired (24 hours), or a reviewed file changed. Re-run `plan` and review again. |
| `LIVE_SCHEMA_CHANGED_SINCE_REVIEW` at apply | The schema moved after you approved. Re-plan; this is intended. |
| Tests fail in `test_vendored.py` | A vendored file changed. Restore it with `git checkout vendor/`. |
