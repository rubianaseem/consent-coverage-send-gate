# Details

## API cost assumptions

I have not looked at any billing or account data. These are sizes measured from the code, not invoices.

- With no API key there are 0 model calls and no cost. The demo, evals, failure suite and tests all run that way.
- With a key, each plan makes at most one model call (alias proposals), and only when the queue has eligible values. Consent values and instruction-shaped values are never sent.
- Measured on the demo: a 463-character system prompt and a 273-character user prompt for 3 eligible values, roughly 190 input tokens. The prompt grows by roughly 25 tokens per queued value. Output is capped at 600 tokens in `cpo/llm.py`.
- Retries (3 attempts) can triple that on a bad day. To price it, multiply by the current per-token rates on Anthropic's pricing page for the model in `ANTHROPIC_MODEL`. The bigger cost is reviewer time on the queue.

## Stack swap

| This repo | Swap for | What changes |
|---|---|---|
| CSV exports | HubSpot exports or API reads, Salesforce reports or SOQL, your warehouse | `fcg/pipeline.load_world` only; keep raw strings |
| Generic ESP status export | Your ESP's member or suppression export | Add its codes to `esp_status` in the registry with provenance |
| Sync manifest file | Timestamps from the connector or warehouse load metadata | `fcg/guard.freshness` input only |
| Mock ESP | Your ESP's send or schedule API | Replace `MockESP.schedule`; keep the idempotency key and the checks in `fcg/sender.py` |
| Hash-based holdout | Your experimentation service | Keep the four logged fields; set `assignment_method` to an allowed value |
| CLI approval | Slack approval (see my hubspot-mcp-slack-approval-agent) | The approver still passes the bundle hash and hold count |
| Claude | Any model with JSON output | `cpo/llm.py`; validation does not change |

## Customise for your stack

1. Run `agent.py plan` on your exports and read `unknown_values.csv`.
2. For each value, check its meaning in the source system, then add the normalised key to `config/flag_values.json` with provenance (for example `checked in HubSpot portal on <date>` or a vendor URL). Bump `registry_version`.
3. Set `max_age_hours` per source in `config/sources.json` to match how often each sync really runs.
4. Decide your consent policy for `soft_opt_in` and `legitimate_interest` with whoever owns compliance. The defaults here are my cautious choices, not legal advice.
5. Build a cases_v3 from your own anonymised value inventory before trusting the numbers.

## Production gaps

- No live connectors. Read-only connectors with their own sync timestamps are the next step.
- The registry grows only by hand. There is no workflow tool for reviewing the queue yet.
- ESP codes are illustrative; each ESP's documented codes need adding with provenance.
- Lift on small campaigns is refused (too few observed rows). That is correct but means a holdout programme across campaigns is needed for real measurement.
- Rendering, deliverability and seed-inbox checks are out of scope.
- Status labels: implemented and tested locally on synthetic data. Not integrated, not production-proven.
