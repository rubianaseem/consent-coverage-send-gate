# Details

## API cost assumptions (no account access, so these are estimates)

Only the optional Claude proposal step costs anything. Without `ANTHROPIC_API_KEY` the cost is zero.

- One call per run, and only if there are model-eligible held values. The demo has 4 eligible values after screening.
- The vendored client asks for at most 600 output tokens. The prompt is a short system message plus a JSON list of `{id, field, raw_value}`. I estimate 1,000 to 2,000 input tokens for 5 to 20 values.
- Default model in the vendored client: `claude-sonnet-4-5` (change it with `ANTHROPIC_MODEL`). At assumed list prices of $3 per million input tokens and $15 per million output tokens, one call is about 2,000 x $3/1M + 600 x $15/1M, roughly $0.015. Check current prices on Anthropic's pricing page before you rely on this.
- Salesforce and HubSpot reads cost API calls, not money. A list of N contacts at page size P is about N/P calls per source per run, twice (plan and execute). Check your daily API allocation.

## Stack swap

| here | swap for | what to keep |
|---|---|---|
| mock Salesforce Contact and Lead | simple-salesforce, the REST query endpoint or Bulk API 2.0 | `required_sf_fields`, count and freshness checks |
| mock HubSpot inclusion list | HubSpot lists API memberships | treat "not a member" as not syncing |
| HubSpot contacts | HubSpot contacts search or a warehouse table (Snowflake, BigQuery) | watermark and server time |
| MockESP | HubSpot marketing email, Klaviyo, Mailchimp or Braze send API | idempotency key per contact per campaign |
| CLI approval | a Slack or Teams approval button that calls `release.approve` | a named human, the full hash, the count |
| n8n or a scheduler | runs `plan` in the morning and `execute` at send time | never runs `approve` |
| Claude | any model behind `cpo.llm.get_client` | the model can only propose; it never loosens alone |

## Customise for your stack

- `config/coverage_policy.json`: inclusion list ID, which reads are required, what to do with sync-pending, freshness and retry limits.
- `config/symbols.json`: confirm what a tick means in your exports. My convention is a tick means yes in the column's own meaning. Check yours before you approve a diff.
- `config/sourced_values.json`: vendor enums with doc links. They are proposals only and never auto-applied.
- `config/approvers.json`: named people who may approve.
- Synthetic samples: swap in your exports with the same columns (see `docs/DATA_CONTRACTS.md`).

## Production gaps (honest list)

- No real connectors. Each read is written against a local mock that serves the documented field names.
- No real ESP. The idempotency and resume logic is tested only against the mock.
- The HubSpot side of "is this contact syncing" is simplified to inclusion-list membership plus the sync flag on the contact. Real portals also have sync errors and paused syncs.
- Converted Leads: a converted Lead's opt-out is still read and counted. Some teams would rather trust only the Contact. That is a policy choice, kept in code, not config.
- Secrets: the code reads environment variables only. Production should use a secrets manager and a dedicated read-only integration user.
- PII: plans and logs use salted pseudonyms. `recipients_private.csv` holds real emails and should live in access-controlled storage with a retention period.
- Legal: what counts as consent depends on jurisdiction and your own policy. These defaults are cautious, but they are not legal advice.
