# Details

## API cost assumptions (public pricing only)

The default path makes no model calls and costs nothing beyond compute. Connectors in this repo only reach a local fixture.

Optional Claude is asked once per plan (retried only on errors), and only when the export's header set is a near match to a reviewed one (at most two headers changed, Jaccard at least 0.7). The payload is the added and removed header names after injection screening, never row data.

| Assumption | Value | Source |
|---|---|---|
| Claude Sonnet 4.5 (default in `.env.example`) | $3 per million input tokens, $15 per million output | Anthropic pricing page, checked 7 Dec 2026 |
| Claude Haiku 4.5 | $1 per million input tokens, $5 per million output | same page |
| Tokens per near-match call | about 400 input, 150 output (my estimate, not measured) | |
| Cost per call | about $0.0035 on Sonnet 4.5, about $0.0012 on Haiku 4.5 | arithmetic on the rows above |
| Calls per weekly export | 0 for an exact match, 1 for a near match (plus error retries) | `rig/proposer.py` |

HubSpot and Salesforce read calls are not billed per call, but they count against each platform's API limits. On the held-out fixture runs the connectors made 65 HTTP requests across 30 cases. Check your own portal and org limits before scheduling this.

## Stack swap

| This repo | Swap for | What changes |
|---|---|---|
| HubSpot properties and list memberships | Marketo field metadata, Salesforce Marketing Cloud data extension schema | connector module and normaliser only; I have not built these |
| Salesforce Contact describe and SOQL | Lead describe, or Dynamics 365 metadata | the `required_sync_fields` policy and fixtures |
| Local fixture server | sandbox portal and org through a read-only integration user | `Http` base URL and auth headers |
| JSONL memory store | a table in your warehouse with the same hash chain | `load_store` and `_append` |
| Sandbox JSON apply | the native import tool, run by a person | nothing; apply stays manual |
| Claude proposer | any model, or none | `proposer.py` client; validation and the 0.8 cap stay |

## Customise for your stack

- `config/connector_policy.json`: freshness window, clock skew, retry caps, page size, inclusion list id, required sync fields.
- `config/memory_policy.json`: TTL (90 days), near-match thresholds, which dropped-column profiles may be remembered as ignored.
- `config/approvers.json`: named approvers with a max tier, plus blocked identities (agents, models, service accounts).
- `config/portal_dependencies.json`: which workflows, lists and reports read which properties. Today a local file; production should read it from the portal.
- `config/policy3.json`: which slice 3 findings hold a row and which only add review items.

## Production gaps

1. Auth: no OAuth or token handling. Connectors would need a read-only integration user and secret management.
2. Live shapes: fixture responses follow the public docs but are not verified against live APIs, versions or edge cases.
3. Coverage model: a simplified model of the documented first-sync opt-out gap. It does not model sync rules, field-level sync direction, sync errors or the Leads versus Contacts precedence.
4. Dependencies: workflow and report references come from a local file, not from the portal.
5. Evaluation: synthetic only, with a scripted oracle reviewer. No real export has been labelled.
6. Memory ownership: production needs an owner per export source and a review cadence for deny entries, which never expire.
7. Inherited weakness: slice 1's number fit counts any value containing a digit, so a revenue band header mapped to a number property can pass value fit. Rows are still held by the number parser, but the mapping is wrong (3 wrong mappings on held-out).
8. Clock ordering: in some held-out sequences the TTL week (dated 120 days on) is week 3, so week 4 is dated earlier than week 3. Memory still behaved as designed, but the dates are not realistic.
