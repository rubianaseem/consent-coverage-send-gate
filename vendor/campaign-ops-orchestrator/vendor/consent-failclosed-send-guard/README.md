# Consent Fail-Closed Send Guard

**Holds every consent, unsubscribe, bounce and subscription value it does not recognise, reconciles opt-outs across CRM, ESP and Salesforce exports, blocks sends on stale syncs, and refuses to report campaign lift unless the holdout was logged.**

Built by Rubia Naseem, GTM Engineer (12+ yrs CRM/RevOps, HubSpot & Salesforce).

Status: implemented and tested locally on synthetic data. Slice 2 of my Marketing Automation flagship, extending [campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator) (vendored unchanged in `cpo/`). The ESP is a mock; the optional Claude path is tested with a scripted fake model only.

## The problem

My slice 1 held-out test failed where it mattered most: values I had not listed ('unsub', 'Opted out', 'Hard bounce', a bracketed address) were treated as sendable. Unknown values failed open.

Real stacks make this worse because opt-outs live in more than one system:

> "If a contact is marked as Unsubscribed in HubSpot, clearing the Email Opt Out checkbox on their Salesforce lead or contact record won't resubscribe them to email communication."
> [HubSpot Knowledge Base, Salesforce sync](https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot)

> "An empty field, purchase, list import, or contact merge cannot by itself lift a customer opt-out."
> [thatsgonna.help, Suppression List Sync That Survives CRM Imports](https://thatsgonna.help/blog/suppression-list-sync-crm-imports)

## What it does

- **Fail-closed value registry**: a value passes only if its normalised form is listed; anything else is HOLD plus a review queue entry. Consent has no alias table at all.
- **Cross-system reconciliation**: CRM, ESP and Salesforce exports are read raw; most restrictive wins, and an opt-out stays sticky even if a newer "subscribed" row appears elsewhere.
- **Freshness gate**: a missing, unparseable, future-dated or stale source sync blocks the campaign, and is checked again at send time.
- **Mandatory selection logging**: every eligible row gets `arm`, `assignment_method`, `p_assigned`, `selection_logged_at`. Lift is refused without them and bounded when outcomes are unobserved, never counted as "did not convert".
- **Optional Claude alias proposals** for unknown values, validated and never applied.
- **One approval** bound to the SHA-256 of the plan, every review file and the validator source.

## Where each step runs

1. **GitHub** stores the code, configs, synthetic samples and the versioned case set.
2. **Your terminal** (Terminal or the Cursor terminal) runs `agent.py` on CSV exports. No API key needed.
3. **Optional Claude** runs only through this code, only if `ANTHROPIC_API_KEY` is set, and only proposes mappings for a person to review.
4. **In HubSpot or your ESP**, a person reads `review_packet.md`, fixes held records at source, and uses the approved `guarded_send_plan.csv` as their static list.
5. **The agent performs no external writes.** It writes local files and a mock ESP log only.

## Guardrails and human in the loop

- Named human approver only; agent, model and service identities are refused in code.
- Full 64-character bundle hash, 24 hour expiry, and the reviewer must confirm the number of held contacts.
- Editing any reviewed file, `config/flag_values.json` or the guard code after approval voids it.
- Holdout contacts are never in the send plan. Instruction-shaped values are hidden and never reach a model.
- Idempotent mock send with retries, resume and hash-chained, pseudonymised logs.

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
slice 1 would send 15; after the guard SEND 5, HOLDOUT 2, HOLD 6, SUPPRESS 5; caught only by slice 2: 8
  C104  slice 1 SEND -> SUPPRESS ESP_SUPPRESSED
  C105  slice 1 SEND -> SUPPRESS SALESFORCE_OPT_OUT
  C110  slice 1 SEND -> HOLD     UNRECOGNISED_SUBSCRIPTION_STATUS
approve as 'claude' -> refused: 'claude' is an agent, model or service identity and can never approve
lift on the legacy audience file: refused (CONTAMINATION, METHOD_NOT_RANDOM, SELECTION_NOT_LOGGED)
send with an ESP sync that is now 28.5h old -> refused: source sync failed the freshness gate at send time
```

## Measured results (cases_v2, synthetic)

Held-out: 20 cases, 242 contacts, hash-locked before any slice 2 validator existed.

| | baseline | slice 1 | slice 2 |
|---|---|---|---|
| Must-not-send contacts emailed | 107 | 74 | 0 |
| Must-not-send caught | 0/107 | 33/107 | 107/107 |
| Stale-sync campaigns blocked | 0/3 | 0/3 | 3/3 |
| Benign values wrongly held | 0/26 | 2/26 | 19/26 |

The cost is large and real: 19 of 26 benign values I had not listed ('Nee', 'Abonniert', 'double opt-in') were held. Lift checks, failure suite (30/30) and limits: [docs/EVALUATION.md](docs/EVALUATION.md).

## How this runs today (and what production would add)

Today: CSV exports in, local files out, a mock ESP, synthetic data I wrote. Production would add read-only HubSpot, Salesforce and ESP connectors, a reviewed process for growing the registry from the queue, sync timestamps taken from the connectors themselves, and a real logged holdout programme.

## More

- [campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator) (slice 1), [email-marketing-agent](https://github.com/rubianaseem/email-marketing-agent), [commit-evidence-calibration-guard](https://github.com/rubianaseem/commit-evidence-calibration-guard) (same selection-logging pattern)
- [SETUP.md](SETUP.md), [Architecture](docs/ARCHITECTURE.md), [Evaluation](docs/EVALUATION.md), [Failure recovery](docs/FAILURE_RECOVERY.md), [Details](docs/DETAILS.md), [Category guide](docs/CATEGORY_GUIDE.md), [Sources](docs/SOURCES.md)
