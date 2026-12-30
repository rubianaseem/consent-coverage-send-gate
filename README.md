This project now lives in [campaign-preflight-and-send-control](https://github.com/rubianaseem/campaign-preflight-and-send-control/tree/main/04-consent-coverage-send-gate). This repository is archived and kept for history.

# consent-coverage-send-gate

**A send gate that checks whether a Salesforce opt-out has actually reached HubSpot before a campaign goes out, re-reads both systems at send time, and can only ever remove recipients after a named human approves.**

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

Slice 4 of my Marketing Automation flagship. It extends [campaign-ops-orchestrator](https://github.com/rubianaseem/campaign-ops-orchestrator) (slice 3) and reuses the sync coverage check from [recurring-crm-import-guard](https://github.com/rubianaseem/recurring-crm-import-guard). Both are vendored unchanged and SHA-256 pinned.

## The problem

My slice 3 checked consent values well, but it trusted that an opt-out in Salesforce had reached HubSpot. HubSpot says that is not guaranteed:

> "If a contact isn't currently syncing between HubSpot and Salesforce (e.g., they aren't in your Salesforce inclusion segment), the email opt-out status won't sync from either system until the contact syncs for the first time." ([HubSpot KB](https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot))

Rereading my own code found two more gaps. Slice 3 only queried the Salesforce Contact object, but Lead has its own opt-out: "Indicates whether the lead doesn’t want to receive email from Salesforce (true) or does (false). Label is Email Opt Out." ([Salesforce Lead reference](https://developer.salesforce.com/docs/atlas.en-us.sfFieldRef.meta/sfFieldRef/salesforce_field_reference_Lead.htm)). And it read Salesforce at plan time, so an opt-out between approval and send was missed.

Exports also carry ticks instead of words and vendor statuses like Mailchimp's "cleaned". As [Lalit (@lalitjangidx) put it](https://x.com/lalitjangidx/status/2125439333695889492), unsubscribed and cleaned files "belong on your suppression list, or your first send goes to people who opted out".

## What it does

- Reads Salesforce Contact **and** Lead opt-outs, HubSpot inclusion-segment membership and HubSpot contacts, with retries, rate limits, resume and freshness checks.
- Flags opt-outs that have not synced yet, or are waiting on a sync, as SUPPRESS, and writes a sync gap report with a suggested fix for each row.
- Holds the whole release if any required read cannot be verified. It never treats a failed read as clean.
- Handles tick and cross symbols and sourced vendor statuses as exact-key proposals that a person approves. A model can suggest tighter rules but never looser ones on its own.
- Re-reads every source at send time. Execution can only remove recipients and refuses anyone added after approval.

## Where each step runs

1. **Your machine, offline:** plan the release from the CSVs plus the four coverage reads (mock servers in this repo).
2. **Optional Claude call:** proposals for held values, only if `ANTHROPIC_API_KEY` is set. Without a key a deterministic proposer runs and the output says so.
3. **You:** read `release_review.md` and `sync_gap_report.csv`, then approve the plan hash as a named human.
4. **Your machine:** execute re-reads all sources, removes newly unsafe rows and sends to a mock ESP with idempotency keys.
5. **Real systems:** nothing. This repo makes no CRM writes, no real sends and no Clay calls.

## Guardrails and human in the loop

Approval is bound to the SHA-256 of the plan, the code and the config, and expires after 24 hours. You have to give a named approver (agent identities are refused) and confirm the recipient count. There is no auto-approve flag. Editing any reviewed file voids the approval. Every step goes into a hash-chained audit log.

## Results (measured, synthetic data)

Fresh held-out set, hash-locked before any slice 4 code, scored once (`python run_evals.py`):

- Opted-out contacts sent, 14 campaign worlds: slice 3 as shipped **41 of 52**, slice 3 plus a Lead query **12 of 52**, slice 4 **0 of 52**. Sendable contacts still sent: 69 of 69 in every lane.
- Re-planning on send-time data without a new approval sent **7 of 7** late joiners. Slice 4 sent 0 of 7.
- Values: releasable released **12 of 13** (slice 3: 0), opt-outs suppressed **20 of 22** (slice 3: 8). Unsafe contacts sent: 0 in every lane.
- Connector faults: 12 of 12 verdicts exact, 0 false holds.

The misses all fail safe. They are in [docs/EVALUATION.md](docs/EVALUATION.md).

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
python run_demo.py --out outputs/demo
python run_evals.py
python -m evals.failure_suite4
python -m unittest discover -s tests
```

Standard library only; no API key needed.

## Example output

```
plan: SEND 5, HOLD 2, SUPPRESS 8; slice 2 said SEND but coverage stopped: D02, D03, D12, D15
execute with the Lead read failing (gave up after 5 attempts (HTTP 503)) -> HELD_UNVERIFIED, sent 0
execute -> DONE: refused additions ['D14']; removed at send time {'D04': ['COVERAGE_OPTOUT_NOT_SYNCED']}
must_not_send contacts sent: 0 of 9; sendable contacts sent: 4 of 4
```

## How this runs today (and what production would add)

Today it runs against local mock servers on synthetic data. Production needs real Salesforce and HubSpot credentials with read-only scopes, a real ESP adapter, a scheduler, and a policy reviewed with your legal team. This is not legal advice. See [docs/DETAILS.md](docs/DETAILS.md).

## More

[SETUP.md](SETUP.md) | [Walkthrough](docs/WALKTHROUGH.md) | [Architecture](docs/ARCHITECTURE.md) | [Data contracts](docs/DATA_CONTRACTS.md) | [Evaluation](docs/EVALUATION.md) | [Failure modes](docs/FAILURES.md) | [Sources and credits](docs/SOURCES.md)
