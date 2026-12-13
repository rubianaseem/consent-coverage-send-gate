# CRM Import Fail-Closed Gate

**Fails closed on every CRM import value and header it does not recognise, raises the risk tier when an unmapped column hides consent data, and grows its picklist registry only through a named human approving a hash-bound diff.**

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

Status: implemented and tested locally on synthetic data. Slice 2 of my Marketing Operations flagship, extending [crm-change-control-plane](https://github.com/rubianaseem/crm-change-control-plane) (vendored unchanged in `ccp/`). The CRM is a local sandbox file; the optional Claude path is tested with a scripted fake model only.

## The problem

My slice 1 already held unknown picklist values, so I measured what it still got wrong: a dropped consent column gave a tier-low plan, a lifecycle rule with no from-stage was rated low, and an opt-out flag its policy did not know about could be flipped from true to false by an import. Sources I checked:

> "The import tool ignores blank cells in a spreadsheet... If an existing record already has a value for the property within HubSpot, blank cells will not clear the existing property value."
> [HubSpot Knowledge Base, Format import files](https://knowledge.hubspot.com/import-and-export/set-up-your-import-file)

> "...you can only update a lifecycle stage value forward with an import."
> [HubSpot Knowledge Base, lifecycle stage in bulk](https://knowledge.hubspot.com/records/change-record-lifecycle-stages-in-bulk)

## What it does

- **Fail-closed registry**: an unrecognised picklist value is HOLD plus a queue entry. Every accepted key carries a source; consent has no alias table at all.
- **Dropped-column gate**: an unimported column with consent-like values under consent wording raises the tier; its cost on benign columns is measured.
- **Header mapping beyond synonyms**: a sourced vocabulary for HubSpot, Salesforce and event-platform exports, accepted only if the values fit. Optional Claude proposals are validated, never applied.
- **Lifecycle checks**: an empty from-stage rule is expanded against current records; a new stage must declare where it sits in the funnel.
- **Obfuscated PII**: `name [at] host [dot] com`, full-width and zero-width characters, spelled-out digits.
- **Reviewed registry growth**: a named human approves a registry diff by its SHA-256; proposals are never auto-applied.

## Where each step runs

1. **GitHub** stores the code, configs, synthetic exports and the versioned case set.
2. **Your terminal** (Terminal or the Cursor terminal) runs `agent.py` on CSV exports and request files. No API key is needed.
3. **Optional Claude** runs only through this code, only if `ANTHROPIC_API_KEY` is set, and only proposes mappings for a person to review.
4. **In HubSpot or Salesforce**, a person reads `review_packet.md`, fixes held rows at source, and uses the approved plan to run the import or change themselves.
5. **The agent performs no CRM writes.** It writes local files and a sandbox JSON copy only.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_demo.py
python run_evals.py
python -m evals.failure_suite
python -m unittest discover -s tests -t .
```

## Example output (run_demo.py, synthetic)

```
1. same file, two plans: slice 1 tier high with 7 ops; slice 2 tier high with 3 ops
   header 'Original Source': slice 1 mapped lead_source, slice 2 unmapped
   DROPPED_CONSENT_COLUMN: column 'Newsletter?' is not imported but holds consent-like values
   caught only by slice 2: row 7 CONSENT_OPTOUT_LIFT (hs_email_optout)
approve as 'claude' -> refused: 'claude' is an agent, model or service identity and can never approve
lifecycle_any_from_lead: slice 1 low, slice 2 high
```

## Guardrails and human in the loop

- Named human approver only; agent, model and service identities are refused in code.
- Full 64-character hash of `review_bundle.json`, 24 hour expiry, and the reviewer states how many review items they read.
- Editing any reviewed file, a validator, a config or the registry overlay after approval voids it.
- Instruction-shaped text never reaches a prompt, plan or log. Sandbox apply is idempotent, resumable and reversible; logs are hash-chained and pseudonymised.

## Measured results (cases_v2, synthetic)

Held-out: 33 import files, 9 change requests, hash-locked before any `cig/` code existed.

| | difflib | slice 1 | slice 2 |
|---|---|---|---|
| Columns mapped to the wrong property | 69 | 0 | 0 |
| Must-hold rows that would import (3 are label errors) | 36/59 | 12/59 | 3/59 |
| Obfuscated PII caught | n/a | 0/9 | 9/9 |
| Dropped columns named at the right severity | n/a | 4/10 | 10/10 |
| Requests rated below their true tier | 7/9 | 7/9 | 0/9 |
| Benign unlisted values held | n/a | 18/18 | 18/18 |

Slice 1 already failed closed on unknown picklist values (21/21 kept out); the gain is elsewhere. Costs are real: all 18 benign unlisted values held, and 14 of 122 unrelated columns wrongly raised. Limits, label errors and commands: [docs/EVALUATION.md](docs/EVALUATION.md).

## How this runs today (and what production would add)

Implemented and tested locally on synthetic CSV exports and a sandbox file. Not integrated with a live CRM, not production-proven. Production would add read-only HubSpot and Salesforce connectors, snapshot timestamps from the connector, a real labelled import sample, and a registry owned by the people who own the picklists.

## More

- [crm-change-control-plane](https://github.com/rubianaseem/crm-change-control-plane) (slice 1), [event-lead-import-agent](https://github.com/rubianaseem/event-lead-import-agent), [consent-failclosed-send-guard](https://github.com/rubianaseem/consent-failclosed-send-guard) (same fail-closed pattern for sends)
- [SETUP.md](SETUP.md), [Architecture](docs/ARCHITECTURE.md), [Evaluation](docs/EVALUATION.md), [Failure recovery](docs/FAILURE_RECOVERY.md), [Details](docs/DETAILS.md), [Sources](docs/SOURCES.md)
