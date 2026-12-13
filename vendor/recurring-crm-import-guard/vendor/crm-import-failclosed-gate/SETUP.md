# Setup

## 1. Environment

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # standard library only
```

## 2. Sample run (no API key)

```bash
python run_demo.py
python run_evals.py
python -m evals.failure_suite
python -m unittest discover -s tests -t .
```

By hand:

```bash
python agent.py init-sandbox
python agent.py plan-import sample_import_hubspot_export.csv --now 2026-11-29T10:00:00Z
python agent.py show runs/<run_id>
python agent.py approve runs/<run_id> --approver rubia --sha256 <full hash from show> --ack-items <count from show> --now 2026-11-29T10:00:00Z
python agent.py apply-sandbox runs/<run_id> --now 2026-11-29T10:00:00Z
python agent.py rollback runs/<run_id>
```

`rubia` is the named human in `config/approvers.json`. Put your own id there; agent-like ids are refused. Use `--now` near the snapshot time because the sample snapshot is dated 2026-11-29 and goes stale after 24 hours.

Registry growth: `registry-diff runs/<run_id> --pick q02=united_kingdom --by rubia`, then `registry-approve <diff> --approver rubia --sha256 <diff hash>`, then `registry-apply <diff>`.

## 3. Optional Claude proposals

```bash
pip install -r requirements-optional.txt
export ANTHROPIC_API_KEY=...   # never commit it
```

The model only proposes header mappings and registry options, and only for review. Everything the repo reports was measured without a model; scripted fake models cover the model code paths in tests.

## 4. Using your own data

Export a contact CSV and a read-only snapshot of the object's properties and dependencies in the shape of `sample_portal_snapshot.json` (including the export time). Run `plan-import` and read `gate_report.json` and `registry_queue.csv`. On a real export, expect many held values the first time; that is the gate working. Add vocabulary and registry entries only for things you have checked, with a source.

## 5. Extending with Cursor, Claude Code, Codex CLI or Grok

Open the folder and point the agent at `CLAUDE.md` or `AGENTS.md`. Good first tasks: add an export style to the vocabulary, add a failure scenario, build a cases_v3. Ask it to run the four verification commands and report held-out numbers without tuning on them. It cannot approve.

## 6. Troubleshooting

- `STALE_SNAPSHOT` or `snapshot too old`: re-export the snapshot or pass `--now` close to its `exported_at`.
- `changed since review`: a reviewed file, validator or the registry overlay changed after approval. Re-plan and re-approve.
- `state how many review items you read`: pass `--ack-items` with the count from `show`.
- `held-out cases changed since they were locked`: restore `evals/cases_v2/heldout.json` from git.
- `vendored slice 1 differs`: restore `ccp/` from git.
- Everything is held: the values are not in the registry. Review the queue.
