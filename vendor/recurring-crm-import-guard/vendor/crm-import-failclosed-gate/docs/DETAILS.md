# Details

## API cost assumptions

I have not looked at any billing or account data. These are sizes measured from the code, not invoices.

- With no API key there are 0 model calls and no cost. The demo, evals, failure suite and tests all run that way.
- With a key, a plan makes at most one header-proposal call (only when unresolved headers exist) and one registry-proposal call (only when eligible queue items exist), plus one optional wording call for the plan text. Consent and instruction-shaped values are never sent.
- Measured with a scripted client on the three samples: header proposal prompts of 1,394 to 1,565 characters of user text and about 305 of system text; registry proposal prompts of 355 to 554 characters; the plan-text prompt 412 to 461 characters. Roughly 700 to 900 input tokens per plan in total. The prompt grows with the number of unresolved headers and queued values.
- Retries (3 attempts) can triple that. Price it with the current per-token rates for the model in `ANTHROPIC_MODEL`. Reviewer time on the queue is the larger cost.

## Stack swap

| This repo | Swap for | What changes |
|---|---|---|
| CSV exports | HubSpot export or CRM Search API, Salesforce report or SOQL, a warehouse table | The reader in `cig/pipeline.plan_import`; keep raw strings |
| `sample_portal_snapshot.json` | HubSpot Properties API or Salesforce describe, read-only | Produce the same snapshot shape with the export time from the API call |
| Sandbox JSON | Staging portal, sandbox org | Replace `ccp/sandbox.py`; keep op ids and the rollback bundle |
| Header vocabulary | Your own export styles | Add entries with `source`; run the evals |
| CLI approval | Slack approval (see my hubspot-mcp-slack-approval-agent) | The approver still passes the bundle hash and item count |
| Claude | Any model that returns JSON | `ccp/llm.py`; validators do not change |

## Customise for your stack

1. Run `plan-import` on your own export and read `gate_report.json` and `registry_queue.csv`.
2. For each queued value, check its meaning in your portal and pick the option through `registry-diff`; a second person can approve it.
3. Add header styles you actually see to `config/header_vocab.json` with a `source` (a doc id or `checked in portal on <date>`).
4. Decide which properties are consent-type in `config/policy_v2.json`; that decides where aliases are refused and where the dropped-column gate escalates.
5. Build a cases_v3 from anonymised real exports before trusting any number here.

## Production gaps

- No live connectors; the snapshot is a file. A stale snapshot is the main real-world risk.
- The vocabulary and header evidence come from synthetic cases that I wrote; real exports will have headers I did not think of, and they will be held, which costs review time.
- The 43 dev rows held for missing consent source show how a strict rule floods a queue when exports lack provenance columns.
- HubSpot's import behaviour on lifecycle and blanks is taken from its documentation, not tested on a portal.
- Status: implemented and tested locally on synthetic data. Not integrated, not production-proven.
