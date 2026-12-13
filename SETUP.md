# Setup

Everything here runs on synthetic data against local mock servers. Nothing is written to a CRM and nothing is sent.

## 1. Virtual environment

```bash
git clone https://github.com/rubianaseem/consent-coverage-send-gate.git
cd consent-coverage-send-gate
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # installs nothing: standard library only (Python 3.10+)
```

## 2. Sample run (no API key)

```bash
python run_demo.py --out outputs/demo      # full story: registry review, plan, approvals, failures, execute
python run_evals.py                        # dev and held-out tables (use --split dev while you change things)
python -m evals.failure_suite4             # 34 failure-injection checks
python -m unittest discover -s tests       # unit tests
```

`run_demo.py` refuses to write into a folder that already has files. Pass a new `--out` each time.

Step by step with the CLI (each step prints the hash and the count you need for the next one):

```bash
python agent.py registry-review  --run outputs/cli
python agent.py registry-approve --run outputs/cli --sha <hash> --approver rubia --ack-loosening <n>
python agent.py plan             --run outputs/cli
python agent.py approve          --run outputs/cli --sha <hash> --approver rubia --ack-send-count <n>
python agent.py execute          --run outputs/cli
```

## 3. Optional: Claude proposals

```bash
pip install -r requirements-optional.txt
cp .env.example .env    # then set ANTHROPIC_API_KEY in your shell; the code reads the environment, not the file
export ANTHROPIC_API_KEY=...   # optional: export ANTHROPIC_MODEL=...
python run_demo.py --out outputs/demo-model
```

The model only sees held values that passed the instruction screen. Consent-shaped values are never sent to it. Its output is a proposal: anything that would loosen the rules is dropped unless the deterministic proposer agrees, and a human still approves the diff. If the key is missing or the call fails, the output says "offline deterministic". It never claims a model ran.

## 4. Real data sources (what you would wire up)

| read | real source | scope needed |
|---|---|---|
| `sf_contact` | SOQL `SELECT Id, Email, HasOptedOutOfEmail, LastModifiedDate FROM Contact` | read-only integration user |
| `sf_lead` | the same on `Lead` (add `IsConverted` if you want to skip converted leads explicitly) | read-only |
| `hs_memberships` | HubSpot lists API, memberships of the Salesforce inclusion list | `crm.lists.read` |
| `hs_contacts` | HubSpot contacts search for the campaign audience (email, opt-out, sync flag) | `crm.objects.contacts.read` |

Replace the base URL in `ops4/connectors4.py` with an adapter for your client library. Keep the verdict contract (OK, or a refusal reason) and the `required_sf_fields` check. Put the inclusion list ID in `config/coverage_policy.json`. Keep credentials in environment variables or a secrets manager. Never put them in the config files, the run folders or the audit log.

## 5. Extending it with an AI coding tool

Open the repo in Cursor, Claude Code, Codex CLI or Grok and point it at `AGENTS.md` (or `CLAUDE.md`). Prompts that work well:

- "Add a read for HubSpot subscription-type status using the same verdict contract as connectors4.read, with a failure-suite check."
- "Add a dev case for <new export value> to evals/build_cases_v2.py as a new version (v2.1); do not touch the locked v2 files."

Rules for any tool: never edit `vendor/`, never add an auto-approve path, never change the held-out cases to make a number go up, and run the four commands above before you commit.

## 6. Troubleshooting

| symptom | cause and fix |
|---|---|
| `vendored files differing from their SHA-256 pins: N` | something under `vendor/` changed. Restore it with `git checkout vendor/`. |
| `... exists; pass a new --out folder` | run folders are never overwritten. Pick a new folder. |
| `HELD_UNVERIFIED, sent 0` | a coverage read failed or was stale. Check `release/execution_log.jsonl` for the reason. Nothing was sent. |
| `approval is void` | a reviewed file, a source file or the bundle changed after approval. Re-plan and approve again. |
| `refused: confirm the number of recipients` | pass `--ack-send-count` equal to the SEND count shown in the review. |
| port errors in tests | the mock servers bind to 127.0.0.1 on a free port. Another sandbox may block local sockets. |
