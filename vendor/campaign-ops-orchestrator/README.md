# Campaign Ops Orchestrator, slice 3

**Campaign checks that read each source's own clock, grow the consent-value registry only through a reviewed and hash-bound diff, and keep one person from sitting in one campaign's holdout while another campaign emails them.**

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

Status: implemented and tested locally on synthetic data with mock connectors. Slice 3 of my Marketing Automation flagship. It vendors [consent-failclosed-send-guard](https://github.com/rubianaseem/consent-failclosed-send-guard) (slice 2) unchanged, which vendors [campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator) (slice 1). Both are pinned by SHA-256.

## The problem

Slice 2 held every consent value it did not recognise. Three gaps remained: its freshness check trusted a "last synced" time that the export job wrote about itself, the hold queue only ever grew, and holdouts were per campaign.

> "A contact who opts out on Tuesday and gets contacted Wednesday because the suppression list only refreshes weekly has, from a regulatory standpoint, not been suppressed at all."
> [Secure Privacy, Salesforce and HubSpot Consent Sync](https://secureprivacy.ai/blog/salesforce-and-hubspot-consent-sync-closing-the-crm-compliance-gap)

> "If a contact isn't currently syncing between HubSpot and Salesforce... the email opt-out status won't sync from either system until the contact syncs for the first time."
> [HubSpot Knowledge Base](https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot)

## What it does

- **Read-only connector contracts** for HubSpot-, Salesforce- and ESP-shaped sources, tested against local fixture servers: pagination, 429 Retry-After, 5xx backoff, crash resume. A snapshot is accepted only if its own record timestamps and HTTP Date pass; otherwise the manifest entry is missing and slice 2 blocks.
- **Reviewed registry growth** from slice 2's hold queue. An offline proposer suggests exact-key additions, a validator checks them against what the other systems say, and a named human approves the SHA-256 of the diff plus evidence.
- **Consent is never auto-mapped.** A model may tighten, never loosen on its own, never approve.
- **Cross-campaign holdout programme**: a persistent global holdout, contamination detection (held out of one campaign, sent by another inside its window, including external send logs), logged selection, IPW lift with bounds.
- **Refusals**: lift without logged selection, stale or truncated snapshots, edited reviews.

## Where each step runs

1. **GitHub** stores the code, config, synthetic samples and the hash-locked eval cases.
2. **Terminal or Cursor terminal** runs `run_demo.py`, `agent.py` and the evals. No API key is needed.
3. **Optional Claude** runs only through this code if `ANTHROPIC_API_KEY` is set, and only adds proposals. I have not run a live Claude test; the proposal path is tested with a scripted fake model and the offline proposer.
4. **In HubSpot, Salesforce or your ESP**, a person reads `registry_review.md`, decides, and makes any real change by hand.
5. **The code performs no writes.** It reads mock servers on 127.0.0.1 and writes local files.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_demo.py
python run_evals.py --write
python -m evals.failure_suite3
python -m unittest discover -s tests -t .
```

## Example output (run_demo.py, synthetic)

```
sync with a truncated Salesforce snapshot: ok=False; salesforce TRUNCATED_SUSPECT (fetched 18 of reported total 40); no salesforce manifest entry
approve (agent identity) -> refused: 'claude' is an agent, model or service identity and can never approve
apply after editing the reviewed diff -> refused: registry_diff.json changed since review; approval is void
held benign variants released: ['C119', 'C120', 'C121', 'C122', 'C129'] (5 of 5)
must-not-send contacts sent after growth: 0 of 14 labelled []
benign but deliberately still held: ['C126']
```

## Guardrails and human in the loop

- Named human approver only, full 64-character hash, the loosening count acknowledged, 24 hour expiry.
- Editing the diff, evidence, lexicon or validator code after approval voids it.
- Instruction-shaped values are hidden and never reach a model.
- Connectors use GET only; the fixture servers reject every other method.

## How this runs today (and what production would add)

Everything runs on mock servers and synthetic CSVs. Held-out results (cases_v1.2, synthetic): 10 of 11 releasable benign variants released, 0 of 69 must-not-send contacts sent (slice 2: 0 of 69, it holds everything), 10 of 10 unsafe snapshots blocked (slice 2's job-written manifest: 2 of 10), 6 of 6 contamination pairs found (slice 2: 0). Where it does not help: clean IPW has lower bias but not lower error when holdouts are small or outcomes are mostly unobserved, and the offline proposer missed one variant. The held-out set was seen twice and changed once; see `evals/heldout_runs.md`. Real API shapes, auth, rate limits and the Salesforce inclusion-segment gap are not covered; see `docs/DETAILS.md`.

## More

[SETUP.md](SETUP.md) | [Architecture](docs/ARCHITECTURE.md) | [Data contracts](docs/DATA_CONTRACTS.md) | [Evaluation](docs/EVALUATION.md) | [Details and production gaps](docs/DETAILS.md) | Slice 2: [consent-failclosed-send-guard](https://github.com/rubianaseem/consent-failclosed-send-guard) | Slice 1: [campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator)
