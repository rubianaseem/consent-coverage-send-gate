# Details

## API cost assumptions (no account financial access)
I did not look at any account, billing or pricing data. These are order-of-magnitude assumptions you should replace with your own.
- Connectors: read-only GETs. One snapshot is about `records / page size` requests per source. At 100 records per page, 50,000 contacts is 500 requests for HubSpot-style paging; check your plan's rate and daily limits in each vendor's documentation.
- Optional model: the proposer sends only queued unknown values (a few to a few hundred short strings) in one call, with up to 3 attempts. A rough budget is under 5,000 input tokens and under 2,000 output tokens per review. Check the model provider's current pricing page for your model.
- Everything else is local compute.

## Stack-swap table
| piece | here | swap for |
|---|---|---|
| CRM source | mock HubSpot-shaped server | HubSpot, Salesforce, Dynamics, Pipedrive read APIs or scheduled CSV exports |
| ESP source | mock event feed | any ESP with an events or members export that has event times |
| Salesforce source | mock SOQL-shaped server | Salesforce reports or Bulk API exports |
| proposer | offline lexicon, optional Claude | any model behind the same validator |
| approval | named human in `config/approvers.json` | your SSO or ticket system, keeping the hash binding |
| ledger | local hash-chained JSONL | a database table with append-only permissions |

## Customise for your stack
1. Map your fields: `config/lexicon.json` has `flag_fields` polarity (does yes block or allow) and status fields.
2. Set `config/connector_policy.json`: retries, ESP lag bound (`max_event_lag_hours`), minimum count ratio.
3. Set `config/holdout_program.json`: global and per-campaign shares, salts (use secret salts of your own), minimum arm size.
4. Add your approvers.
5. Add your own edge cases to the case builder, bump the version, and re-lock.
I use no SFMC or Marketo specifics here and have not tested against them.

## Design choices worth knowing
- A manifest entry is the snapshot's own server time and exists only for an accepted snapshot. A quiet but healthy CRM passes (equal watermark is not a regression). A CRM that is stale but self-consistent cannot be detected from its own data; only the last accepted watermark and counts can catch a regression.
- Loosening needs corroboration from every other system for every contact carrying the value, worst case. That keeps `Nee!` held when one carrier is opted out in Salesforce (demo contact C126), a deliberate cost.
- Registry growth adds exact keys. It never adds fuzzy matching, and it never touches consent.

## Production gaps
- Mock server shapes are simplified; real auth, token refresh, rate-limit headers, bulk endpoints and API versions are untested.
- No live Claude test was run, so prompt quality and cost on real queues are unmeasured.
- Salesforce inclusion-segment gap (HubSpot documents that contacts outside it do not sync opt-outs until first sync) is not checked.
- Approvers are a JSON file, not real identity. A person with repo write access could add themselves; use branch protection.
- Window-based contamination assumes send dates are accurate; the external log is only as good as the tool that wrote it.
- The lift simulation assumes overlap unrelated to outcomes within an arm. Targeting that depends on outcomes would still bias the clean estimate.
- Synthetic data only: no real contacts, no legal advice, no claim of compliance with any regulation.
