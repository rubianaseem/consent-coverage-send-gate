# Data contracts

All sample files are synthetic (`.example` domains) and labelled on their first line.

## Connector responses (mock shapes, simplified from public documentation, not verified against live accounts)
| source | request | records | own timestamp | next page | extra |
|---|---|---|---|---|---|
| hubspot | `GET /crm/v3/objects/{contacts,subscriptions,suppression}?limit&after` | `results[].properties` | `lastmodifieddate` | `paging.next.after` | Date header |
| salesforce | `GET /services/data/v59.0/query?q=` | `records[]` (`Email`, `HasOptedOutOfEmail`) | `SystemModstamp` | `nextRecordsUrl` | `totalSize` |
| esp | `GET /v3/events?cursor&limit` | `events[]` (`email`, `type`) | `event_time` | `next_cursor` | `total` |

Snapshot verdicts (first match wins): FETCH_FAILED, FUTURE_TIMESTAMP, SNAPSHOT_DRIFT, TRUNCATED_SUSPECT, STALE_LAG (ESP only), STALE_REGRESSION, else OK. TIMESTAMP_MISSING if a record has none. Equal watermarks are fine. Only OK advances `connector_state.json` and earns a manifest entry. Policy values: `config/connector_policy.json`.

## Files written by a sync
`synced/contacts.csv`, `subscriptions.csv`, `suppression.csv`, `salesforce_optout.csv`, `esp_status.csv` (latest event per address by `event_time`; tie goes to the most restrictive), `sync_manifest.json` (source to the snapshot's server time, absent when not accepted), `sync_evidence.json` (verdict, record count, watermark, passes, sleeps).

## Registry review
- `registry_diff.json`: `base_registry_sha256`, `changes[]` of `{field, key, state, raw_example, proposer, loosens, queue_id}`, `loosening_count`. Keys are exact (slice 2's `key()` form); no fuzzy matching is ever added.
- `registry_evidence.json`: per queue item `{queue_id, field, value_shown, contacts, corroboration{esp,sf}, decision}` plus every rejected proposal with its reason. Corroboration is computed from the exports, worst case over the contacts carrying the value.
- `registry_review_bundle.json`: SHA-256 of the three review files and of `ops3/registry_growth.py`, `config/lexicon.json`, `registry_policy.json`, `approvers.json`. Approval binds to the SHA-256 of this bundle.
- `registry_approvals.jsonl`: hash-chained `{approver, review_sha256, ack_loosening, expires_at}`.

## Holdout programme
- Ledger events: `global_selection` (rows `{contact_id, arm, assignment_method, p_assigned}`), `campaign` (window, assignments, sent, send_date), `external_sends` (`{contact, campaign_id, date}`).
- Assignment rows must carry `contact_id, arm, assignment_method, p_assigned (0 to 1 exclusive), selection_logged_at`; otherwise lift is refused.
- `sample_external_sends.csv`: `contact_id, campaign_id, sent_date, source_tool`; ids are trimmed and upper-cased, dates may be ISO or day/month/year, unusable rows are counted and rejected.
- Contamination: contact held out of X, sent by Y other than X on a date inside X's inclusive window.
