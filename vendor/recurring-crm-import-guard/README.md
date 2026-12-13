# Recurring CRM Import Guard

**Remembers what a named human already reviewed for a weekly export, re-checks that memory against a live, source-dated schema, and holds rows whose Salesforce opt-out will not reach HubSpot because the contact is not syncing.**

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

Status: implemented and tested locally on synthetic data. Slice 3 of my Marketing Operations flagship; slice 2 is vendored unchanged and SHA-256 pinned.

## The problem

Slice 2 fails closed and held 18 of 18 benign unlisted values. Weekly event exports repeat the same quirks, so the same review repeats. Slice 2 also trusted a snapshot file's own export time and could not see unsynced opt-outs:

> "If a contact isn't currently syncing between HubSpot and Salesforce (e.g., they aren't in your Salesforce inclusion segment), the email opt-out status won't sync from either system until the contact syncs for the first time."
> [HubSpot Knowledge Base, sync Salesforce leads and contacts](https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot)

> "One renamed picklist value and the sync goes blank."
> [SparkSMB on X, 24 Nov 2026](https://x.com/Spark_SMB/status/2125275121824776301)

## What it does

- **Read-only connectors** (HubSpot properties, memberships, contacts; Salesforce describe, SOQL) judged by the source's own timestamps, with 429 Retry-After, backoff, resume, drift and truncation checks.
- **Reviewed mapping memory** keyed by the header fingerprint: exact match, 90 day TTL, bound to each property definition's hash, never for consent.
- **Deny entries** ("here NA means not assigned") only tighten, so they never expire.
- **Schema change holds** for rows writing an option relabelled since the last approved snapshot.
- **Sync coverage**: Salesforce opted out, HubSpot not, contact not syncing: row held. Unverifiable coverage holds every row.

## Where each step runs

1. **GitHub** stores the code, config, synthetic exports and the hash-locked case set.
2. **Terminal or the Cursor terminal** runs `run_demo.py`, `agent.py` and the evals. No API key is needed.
3. **Optional Claude** runs only through this code when `ANTHROPIC_API_KEY` is set, and only suggests renamed headers. It never approves or applies.
4. **In HubSpot or Salesforce**, a person reads `review_packet3.md`, fixes held rows at source, and runs the import themselves.
5. **The code performs no CRM writes.** It reads a fixture server on 127.0.0.1 with GET only and writes local files and a sandbox JSON copy.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_demo.py
python run_evals.py --write
python -m evals3.failure_suite3
python -m unittest discover -s tests -t .
```

## Example output (run_demo.py, synthetic)

```
week 1: slice 2 alone 6 review items; slice 3 7 (memory none); slice 3 holds rows [5]
COVERAGE_OPTOUT_NOT_SYNCED row 5: Salesforce Contact is opted out; this contact is not syncing with HubSpot...
approve memory as 'claude' -> refused: 'claude' is an agent, model or service identity and can never approv...
week 2 (same header set): slice 2 alone 7 review items; slice 3 4 (memory applied); slice 3 holds rows [3, 5]
rollback of week 2 restores the sandbox exactly: True
MEMORY_PROFILE_ESCALATED: column 'Newsletter edition' was confirmed as not imported when it looked like DRO...
```

## Guardrails and human in the loop

- A named human approves memory and plans with the full SHA-256; agent and model identities are refused in code.
- Review-item count acknowledged, 24 hour expiry; any edit to reviewed files, config or code voids approval.
- Apply re-reads the live schema and refuses if it changed; apply is idempotent and resumable, with rollback.
- A tampered memory store disables memory. Instruction-shaped text never reaches a prompt, packet or log; logs are hash-chained, emails masked.

## Measured results (held-out cases_v3, synthetic)

Hash-locked before any slice 3 code. Weeks 2 to 4 of 12 recurring sources (36 files):

| | slice 2 | slice 2 + global registry | slice 3 |
|---|---|---|---|
| Must-hold rows that would import | 17/94 | 21/94 | 0/94 |
| Benign rows held | 111/231 | 13/231 | 61/231 |
| Review items | 238 | 130 | 210 |
| Review items, unchanged-header weeks only | 72 | 36 | 30 |

Connectors: unsafe snapshots blocked 15/15 (a job-written file: 3/15), no false alarms. Coverage: 42/42 must-hold rows held (slice 2: 0/42), 0/41 false holds.

Where it does not help: renamed or injected headers, relabelled options and expired memory cost more review than slice 2. A global registry is cheaper but imported 21 rows it should not. See [docs/EVALUATION.md](docs/EVALUATION.md).

## How this runs today (and what production would add)

| Part | Status |
|---|---|
| Connectors, memory, coverage, approval | Implemented, tested locally |
| Optional Claude proposer | Implemented, tested with a scripted fake only |
| Live HubSpot or Salesforce | Not integrated (no auth, fixture shapes only) |
| Production | No |

Production would add OAuth connectors, a real labelled import sample (I only have synthetic data), and memory owned by each export's owner.

## More

- Slice 1 [crm-change-control-plane](https://github.com/rubianaseem/crm-change-control-plane), slice 2 [crm-import-failclosed-gate](https://github.com/rubianaseem/crm-import-failclosed-gate), [campaign-ops-orchestrator](https://github.com/rubianaseem/campaign-ops-orchestrator) (same connector pattern)
- [SETUP.md](SETUP.md), [Architecture](docs/ARCHITECTURE.md), [Evaluation](docs/EVALUATION.md), [Walkthrough](docs/WALKTHROUGH.md), [Details](docs/DETAILS.md), [Sources](SOURCES.md)
- Original inspiration, reference only: https://lnkd.in/p/eJhCh6P5 (its linked repo was not inspected)
